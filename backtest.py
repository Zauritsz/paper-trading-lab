#!/usr/bin/env python3
"""Backtest of the paper_engine signal rules on Hyperliquid candle history (paper research only).

Replays paper_engine.evaluate() bar by bar (15m) on the top-volume perps, with the SAME rules/CFG the live engine uses:
  entry at the signal bar close (+slippage), SL first when SL and TP touch in the same bar (conservative),
  TP1 = 50% off and stop to break-even, TP2 = rest, 12h time stop, fees + slippage charged in R.
Known gaps (all make the backtest slightly different from live): no whale/OI score bonuses (not available historically),
funding assumed neutral, survivorship (today's top-volume coins), one position per coin at a time.

Then compares portfolio rules on the same signals (compounded, 100 start):
  OLD  max 3 open, max 2 same direction, flat 3% risk
  NEW  max 4 open, max 3 same direction, risk by slot 3% / 2% / 1% (same-direction total stays 6%), total open risk cap 8%

Usage: python backtest.py [days=30] [n_coins=20]
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_engine as e  # noqa: E402

DAYS = int(sys.argv[1]) if len(sys.argv) > 1 else 30
NCOINS = int(sys.argv[2]) if len(sys.argv) > 2 else 20
CFG = e.CFG
W = 80  # same window length the live engine fetches


def universe():
    meta, ctxs = e.api({"type": "metaAndAssetCtxs"})
    rows = []
    for u, c in zip(meta["universe"], ctxs):
        try:
            vol, oi = float(c["dayNtlVlm"]), float(c["openInterest"]) * float(c["markPx"])
        except Exception:
            continue
        if ":" not in u["name"] and vol >= CFG["min_day_vol"] and oi >= CFG["min_oi_usd"]:
            rows.append((u["name"], vol, c))
    rows.sort(key=lambda r: -r[1])
    return rows[:NCOINS]


def simulate(sig, c15, i):
    """Walk forward from bar i. Returns (R_net, exit_bar_index, exit_reason)."""
    d = 1 if sig["side"] == "LONG" else -1
    entry, sl, tp1, tp2 = sig["entry"], sig["sl"], sig["tp1"], sig["tp2"]
    R = abs(entry - sl)
    stop, hit1 = sl, False
    cost_r = (2 * CFG["fee_side"] + CFG["slip_side"]) / sig["stop_pct"]
    for j in range(i + 1, min(len(c15), i + 1 + int(CFG["time_stop_h"] * 4))):
        b = c15[j]
        if (d == 1 and b["l"] <= stop) or (d == -1 and b["h"] >= stop):
            r = (0.5 * CFG["tp1_r"] if hit1 else -1.0)
            return r - cost_r, j, ("BE" if hit1 else "SL")
        if not hit1 and ((d == 1 and b["h"] >= tp1) or (d == -1 and b["l"] <= tp1)):
            hit1, stop = True, entry
        if hit1 and ((d == 1 and b["h"] >= tp2) or (d == -1 and b["l"] <= tp2)):
            return 0.5 * CFG["tp1_r"] + 0.5 * CFG["tp2_r"] - cost_r, j, "TP2"
    j = min(len(c15) - 1, i + int(CFG["time_stop_h"] * 4))
    if j <= i or j >= len(c15):
        return None  # still open at the end of history: ignore
    rest = d * (c15[j]["c"] - entry) / R
    r = (0.5 * CFG["tp1_r"] + 0.5 * rest) if hit1 else rest
    return r - cost_r, j, "TIME"


def portfolio(signals, variant, base=0.03):
    sigs = sorted(signals, key=lambda s: (s["t_in"], -s["score"]))
    eq, peak, maxdd, open_, taken, curve = 100.0, 100.0, 0.0, [], 0, []
    slots = [0.03, 0.02, 0.01]
    for s in sigs:
        # settle exits
        for o in [o for o in open_ if o["t_out"] <= s["t_in"]]:
            eq += o["eq_in"] * o["risk"] * o["R"]
            open_.remove(o)
            peak = max(peak, eq)
            maxdd = min(maxdd, eq / peak - 1)
        same = [o for o in open_ if o["side"] == s["side"]]
        if any(o["coin"] == s["coin"] for o in open_):
            continue
        if variant == "OLD":
            if len(open_) >= 3 or len(same) >= 2:
                continue
            risk = base
        else:
            if len(open_) >= 4 or len(same) >= 3:
                continue
            risk = slots[len(same)]
            if sum(o["risk"] for o in open_) + risk > 0.08:
                continue
        open_.append(dict(s, risk=risk, eq_in=eq))
        taken += 1
    for o in open_:
        eq += o["eq_in"] * o["risk"] * o["R"]
        peak = max(peak, eq)
        maxdd = min(maxdd, eq / peak - 1)
    return eq, maxdd, taken


def stats(rs):
    if not rs:
        return "n=0"
    w = [r for r in rs if r > 0]
    gp, gl = sum(w), -sum(r for r in rs if r <= 0)
    return f"n={len(rs):4d}  win {100*len(w)/len(rs):4.0f}%  avgR {sum(rs)/len(rs):+.3f}  PF {(gp/gl if gl else float('inf')):.2f}  sumR {sum(rs):+.1f}"


def trend4h(h1):
    """EMA20/50 trend on 4H bars built from the last 1H bars (needs ~240 of them)."""
    h1 = h1[-(len(h1) // 4) * 4:]
    bars = [{"c": h1[k + 3]["c"]} for k in range(0, len(h1), 4)]
    return e.trend_state(bars) if len(bars) >= 55 else "n/a"


def collect(names, ctxs, data, ov):
    saved = {k: CFG[k] for k in ov}
    CFG.update(ov)
    btc15, btc1h = data["BTC"]
    out = []
    try:
        for coin in names:
            c15, c1h = data[coin]
            if not c15 or not isinstance(c1h, list):
                continue
            busy_until = -1
            ctx = {"funding": 0.0000125}
            for i in range(W, len(c15) - 2):
                if i <= busy_until:
                    continue
                t = c15[i]["T"]
                long1h = [x for x in c1h if x["T"] <= t][-240:]
                bh = [x for x in btc1h if x["T"] <= t][-W:]
                if len(long1h) < 55 or len(bh) < 55:
                    continue
                btc = e.trend_state(bh)
                b4 = trend4h([x for x in btc1h if x["T"] <= t][-240:])
                setup, why = e.evaluate(coin, ctx, long1h, c15[i - W + 1:i + 1], btc, {}, None, None, b4)  # same call the live engine makes
                if not setup:
                    continue
                t4 = trend4h(long1h)
                res = simulate(setup, c15, i)
                if not res:
                    continue
                R, j, why_out = res
                busy_until = j
                out.append(dict(coin=coin, side=setup["side"], setup=setup["setup"], score=setup["score"], t_in=t, t_out=c15[j]["T"], R=R, out=why_out, btc=btc, t4=t4, b4=b4))
    finally:
        CFG.update(saved)
    return out


def main():
    uni = universe()
    names = [u[0] for u in uni]
    print(f"Backtest {DAYS}d on {len(names)} coins")
    bars15, bars1h = DAYS * 96 + W + 60, DAYS * 24 + 90

    def pull(c):
        err = ""
        for attempt in range(5):
            try:
                a = e.candles(c, "15m", bars15)
                time.sleep(0.3)
                return c, a, e.candles(c, "1h", bars1h)
            except Exception as ex:
                err = str(ex)[:50]
                time.sleep(1.5 * (attempt + 1))
        return c, None, err

    with ThreadPoolExecutor(max_workers=2) as ex:
        data = {c: (a, b) for c, a, b in ex.map(pull, set(names) | {"BTC"})}
    if not isinstance(data["BTC"][1], list):
        sys.exit("BTC data failed to load: " + str(data["BTC"][1]))
    V = [
        ("LIVE rules (4H filter on)", {}, lambda s: True),
        ("same, 4H filter OFF (old rules)", {"require_4h": False}, lambda s: True),
        ("live, pullback only", {}, lambda s: s["setup"] == "pullback"),
        ("live, breakout only", {}, lambda s: s["setup"] == "breakout"),
        ("live, BTC-4H filter OFF", {"require_btc4h": False}, lambda s: True),
    ]
    cache = {}
    print(f"{'variant':34s} {'n':>5} {'win%':>5} {'avgR':>7} {'PF':>5} | {'1st half':>8} {'2nd half':>8} | OLD-rules 100->  maxDD")
    for name, ov, flt in V:
        key = tuple(sorted(ov.items()))
        if key not in cache:
            cache[key] = collect(names, None, data, ov)
        sg = [s for s in cache[key] if flt(s)]
        if not sg:
            print(name, "no signals")
            continue
        sg.sort(key=lambda s: s["t_in"])
        mid = sg[len(sg) // 2]["t_in"]
        rs = [s["R"] for s in sg]
        a = [s["R"] for s in sg if s["t_in"] < mid]
        b = [s["R"] for s in sg if s["t_in"] >= mid]
        w = [r for r in rs if r > 0]
        gl = -sum(r for r in rs if r <= 0)
        eq, dd, n = portfolio(sg, "OLD")
        print(f"{name:34s} {len(rs):5d} {100*len(w)/len(rs):5.0f} {sum(rs)/len(rs):+7.3f} {(sum(w)/gl if gl else 9.99):5.2f} | {sum(a)/max(len(a),1):+8.3f} {sum(b)/max(len(b),1):+8.3f} | {eq:8.1f} {dd*100:6.1f}%  (taken {n})")
        if name.startswith("LIVE"):
            for k in ("LONG", "SHORT"):
                x = [s["R"] for s in sg if s["side"] == k]
                print(f"   {k:5s} n={len(x)} avgR {sum(x)/max(len(x),1):+.3f}")
            eq, dd, n = portfolio(sg, "NEW")
            print(f"   NEW trade-limit rules on the same signals: {eq:.1f}  maxDD {dd*100:.1f}% (taken {n})")


if __name__ == "__main__":
    main()
