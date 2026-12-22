#!/usr/bin/env python3
"""qwen4-alpha paper engine v4 - deterministic scan / entry / exit loop.

Why this exists: the LLM tick was spending 3+ minutes per run (35-65K prompt tokens,
single llama-server slot) and then failing hard gates that no public API can satisfy.
All mechanical work (indicators, gates, sizing, SL/TP bookkeeping, journaling) now runs
here in ~5 s. The LLM is only needed for the optional review step.

Usage:
  python paper_engine.py            # one tick: manage open positions, look for one entry
  python paper_engine.py --dry      # evaluate only, write nothing (prints the decision table)
  python paper_engine.py --report   # human-readable status report

Venue model: Hyperliquid perps, isolated 1-3x, paper fills with fee + slippage + funding.
Output: prints "[SILENT]" when nothing happened (so cron stays quiet), else event lines.
"""
import contextlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

LAB = Path(os.environ.get("TRADING_LAB_DIR") or Path(__file__).resolve().parent)  # state files live next to the code unless overridden
INFO = "https://api.hyperliquid.xyz/info"
S = requests.Session()

PORTFOLIO = LAB / "paper_portfolio.json"
METRICS = LAB / "performance_metrics.json"
COOLDOWN = LAB / "cooldown_tracker.json"
JOURNAL = LAB / "trade_journal.jsonl"
EVAL_OUT = LAB / "last_eval.json"
DECISIONS = LAB / "decisions.jsonl"
OI_HIST = LAB / "oi_history.json"
LIVE = LAB / "live_candidates.json"
LOCK = LAB / ".engine.lock"
LESSONS = LAB / "strategy_improvements.md"

# Paper accounts share the same accounting code. "qwen" = the rules engine (Qwen's account),
# "claude" = Claude's discretionary desk (entries via claude_trader.py, exits managed by this engine's tick).
ACCOUNTS = {
    "qwen": dict(portfolio=LAB / "paper_portfolio.json", cooldown=LAB / "cooldown_tracker.json",
                 journal=LAB / "trade_journal.jsonl", lessons=LAB / "strategy_improvements.md"),
    "claude": dict(portfolio=LAB / "claude_portfolio.json", cooldown=LAB / "claude_cooldown.json",
                   journal=LAB / "claude_journal.jsonl", lessons=LAB / "claude_lessons.md",
                   # Claude's own rules (not Qwen's): discretionary, conviction-sized, wider stops allowed, more positions,
                   # longer holds, higher leverage ceiling. Paper only. Kept: real fees/slippage/funding and a hard drawdown halt.
                   cfg=dict(max_leverage=5.0, max_total_lev=6.0, max_open=5, max_same_dir=4, min_notional=10,
                            time_stop_h=48, min_stop_pct=0.004, max_stop_pct=0.10, min_net_rr=1.3,
                            cooldown_losses=3, cooldown_h=6.0, rolling_loss_pct=0.12, weekly_loss_pct=0.22, monthly_loss_pct=0.35)),
}

CFG = dict(
    # universe
    # $100 account trades ~$300 notional, so $5M/day volume is plenty; 25M left only 6 coins in today's tape
    min_day_vol=5e6, min_oi_usd=8e6, n_major=6, n_movers=10,
    # risk (kept inside the original 3-5% / tier rules; lower end on purpose)
    risk_pct={1: 0.02, 2: 0.02, 3: 0.015}, max_leverage=3.0, max_total_lev=4.0,
    max_open=3, max_same_dir=2, min_notional=12.0,
    # friction (HL taker 0.045%/side + slippage)
    fee_side=0.00045, slip_side=0.0003, assumed_hold_h=6.0,
    # stop / targets
    atr_mult=1.5, min_stop_pct=0.008, max_stop_pct=0.04, tp1_r=1.5, tp2_r=3.0,
    min_net_rr=1.8,  # blended (50% @ tp1, 50% @ tp2) net of friction, per 1R of risk
    # filters
    rsi_long_max=72, rsi_short_min=28, funding8h_block=0.0006,
    require_btc4h=True,       # skip trades that fight BTC's 4H trend (backtest: positive in both halves)
    require_4h=True,          # 4H EMA20/50 trend must agree with the 1H trade direction (see trend_4h)
    min_score=5.5,  # pullback w/ BTC flat tops out at 5.5-6.5; 6.0 made pullbacks effectively unreachable
    # discipline
    time_stop_h=12.0, cooldown_losses=2, cooldown_h=12.0,
    cooldown_enabled=False,   # paper account: a losing streak no longer pauses entries (streak is still counted and shown)
    # drawdown-circuit-breaker defaults are 2% / 5% / 8% for ~1% risk per trade; scaled x3 for 3% risk
    rolling_loss_pct=0.06, weekly_loss_pct=0.12, monthly_loss_pct=0.20,
    review_after=10,
)


# ----------------------------------------------------------------------------- helpers
def now_ms():
    return int(time.time() * 1000)


def api(payload, timeout=8):
    for attempt in (0, 1):
        try:
            r = S.post(INFO, json=payload, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception:
            if attempt:
                raise
            time.sleep(0.4)


def candles(coin, interval, bars):
    ms = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}[interval]
    n = now_ms()
    raw = api({"type": "candleSnapshot",
               "req": {"coin": coin, "interval": interval, "startTime": n - bars * ms, "endTime": n}})
    out = []
    for c in raw:
        out.append({"t": c["t"], "T": c["T"], "o": float(c["o"]), "h": float(c["h"]),
                    "l": float(c["l"]), "c": float(c["c"]), "v": float(c["v"])})
    return [c for c in out if c["T"] < n]  # closed candles only


def ema(vals, n):
    k = 2 / (n + 1)
    e = vals[0]
    out = [e]
    for v in vals[1:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def rsi(closes, n=14):
    if len(closes) <= n:
        return 50.0
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def atr(cs, n=14):
    trs = [max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"])) for p, c in zip(cs, cs[1:])]
    a = sum(trs[:n]) / n
    for t in trs[n:]:
        a = (a * (n - 1) + t) / n
    return a


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def save(path, obj):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    tmp.replace(path)


# ----------------------------------------------------------------------------- signal
def trend_state(c1h):
    cl = [c["c"] for c in c1h]
    e20, e50 = ema(cl, 20), ema(cl, 50)
    if e20[-1] > e50[-1] and cl[-1] > e50[-1] and e50[-1] > e50[-6]:
        return "up"
    if e20[-1] < e50[-1] and cl[-1] < e50[-1] and e50[-1] < e50[-6]:
        return "down"
    return "flat"


def trend_4h(c1h):
    """EMA20/50 trend on 4H closes built from 1H bars (needs ~220+ 1H bars). Backtest 2026-12-18: aligning with it
    lifted avg R/trade from -0.02 to +0.11 (PF 0.96 -> 1.20), positive in both halves of 50 days."""
    h = c1h[-(len(c1h) // 4) * 4:]
    bars = [{"c": h[k + 3]["c"]} for k in range(0, len(h), 4)]
    return trend_state(bars) if len(bars) >= 55 else "n/a"


def evaluate(coin, ctx, c1h, c15, btc, whales, oi_chg, info=None, btc4=None):
    """Return (setup_dict | None, reason_or_note). Pure function of data -> easy to audit.
    `info` (optional dict) is filled with the intermediate numbers for the dashboard's inspector."""
    info = info if info is not None else {}
    if len(c1h) < 55 or len(c15) < 60:
        return None, "insufficient candle history"
    c1h_all, c1h = c1h, c1h[-80:]  # 1H trend uses the last 80 bars (as validated); the 4H trend uses the full history
    side_state = trend_state(c1h)
    info.update(trend_1h=side_state, btc_1h=btc, oi_change=oi_chg, funding_8h=float(ctx.get("funding", 0)) * 8)
    if side_state == "flat":
        return None, "1H trend flat/mixed (EMA20/50 + slope disagree)"
    side = "LONG" if side_state == "up" else "SHORT"
    if CFG.get("require_4h", True):
        t4 = trend_4h(c1h_all)
        info["trend_4h"] = t4
        if t4 == "n/a":
            return None, "insufficient candle history for the 4H trend"
        if t4 != ("up" if side == "LONG" else "down"):
            return None, f"4H trend not aligned (1H {side_state}, 4H {t4})"
    if coin != "BTC" and CFG.get("require_btc4h", True) and btc4:
        info["btc_4h"] = btc4
        if (side == "LONG" and btc4 == "down") or (side == "SHORT" and btc4 == "up"):
            return None, f"{side.lower()} vs BTC 4H {btc4}trend"
    if coin != "BTC":
        if side == "LONG" and btc == "down":
            return None, "long vs BTC 1H downtrend"
        if side == "SHORT" and btc == "up":
            return None, "short vs BTC 1H uptrend"

    cl = [c["c"] for c in c15]
    e20 = ema(cl, 20)
    a = atr(c15)
    r = rsi(cl)
    last, prev = c15[-1], c15[-2]
    price = last["c"]
    vol_avg = sum(c["v"] for c in c15[-21:-1]) / 20
    stretch = abs(price - e20[-1]) / a
    info.update(rsi_15m=round(r, 1), atr_15m=a, stretch_atr=round(stretch, 2), price=price, ema20_15m=e20[-1],
                vol_ratio=round(c15[-1]["v"] / vol_avg, 2) if vol_avg else None)

    f_hr = float(ctx.get("funding", 0))
    f8 = f_hr * 8
    if side == "LONG" and f8 > CFG["funding8h_block"]:
        return None, f"funding crowded against long ({f8*100:.3f}%/8h)"
    if side == "SHORT" and f8 < -CFG["funding8h_block"]:
        return None, f"funding crowded against short ({f8*100:.3f}%/8h)"

    setup = None
    if side == "LONG":
        touched = min(c["l"] for c in c15[-6:]) <= e20[-1] + 0.25 * a
        if touched and price > e20[-1] and last["c"] > last["o"] and price > prev["c"] and 40 <= r <= 65:
            setup = "pullback"
        hh = max(c["h"] for c in c15[-21:-1])
        if price > hh and last["v"] >= 1.5 * vol_avg and 55 <= r <= CFG["rsi_long_max"] and stretch < 3:
            setup = "breakout"
    else:
        touched = max(c["h"] for c in c15[-6:]) >= e20[-1] - 0.25 * a
        if touched and price < e20[-1] and last["c"] < last["o"] and price < prev["c"] and 35 <= r <= 60:
            setup = "pullback"
        ll = min(c["l"] for c in c15[-21:-1])
        if price < ll and last["v"] >= 1.5 * vol_avg and CFG["rsi_short_min"] <= r <= 45 and stretch < 3:
            setup = "breakout"
    if not setup:
        return None, f"{side} trend ok but no 15m trigger (RSI {r:.0f}, stretch {stretch:.1f} ATR)"

    slip = CFG["slip_side"]
    if side == "LONG":
        entry = price * (1 + slip)
        swing = min(c["l"] for c in c15[-8:]) - 0.2 * a
        sl = min(entry - CFG["atr_mult"] * a, swing)
    else:
        entry = price * (1 - slip)
        swing = max(c["h"] for c in c15[-8:]) + 0.2 * a
        sl = max(entry + CFG["atr_mult"] * a, swing)
    stop_pct = abs(entry - sl) / entry
    if stop_pct > CFG["max_stop_pct"]:
        return None, f"stop too wide ({stop_pct*100:.1f}% > {CFG['max_stop_pct']*100:.0f}%)"
    if stop_pct < CFG["min_stop_pct"]:
        stop_pct = CFG["min_stop_pct"]
        sl = entry * (1 - stop_pct) if side == "LONG" else entry * (1 + stop_pct)
    R = abs(entry - sl)
    d = 1 if side == "LONG" else -1
    tp1, tp2 = entry + d * CFG["tp1_r"] * R, entry + d * CFG["tp2_r"] * R

    paying = (side == "LONG" and f_hr > 0) or (side == "SHORT" and f_hr < 0)
    fund_cost = abs(f_hr) * CFG["assumed_hold_h"] if paying else 0.0
    cost_pct = 2 * (CFG["fee_side"] + CFG["slip_side"]) + fund_cost
    cost_r = cost_pct / stop_pct
    blended = 0.5 * CFG["tp1_r"] + 0.5 * CFG["tp2_r"]
    net_rr = (blended - cost_r) / (1 + cost_r)
    if net_rr < CFG["min_net_rr"]:
        return None, f"net R:R {net_rr:.2f} < {CFG['min_net_rr']} (stop {stop_pct*100:.2f}%, friction {cost_r:.2f}R)"

    # score (ranking + audit trail; hard gates already passed above)
    pts = {"1h_trend": 2.0, "trigger": 2.0 if setup == "breakout" else 1.5}
    pts["btc_aligned"] = 1.0 if (coin == "BTC" or (side == "LONG" and btc == "up") or (side == "SHORT" and btc == "down")) else 0.0
    # breakouts need a volume spike; pullbacks are healthiest on quiet (below-average) volume
    if setup == "breakout":
        pts["volume"] = 1.0 if last["v"] >= 1.2 * vol_avg else 0.0
    else:
        pts["volume"] = 1.0 if sum(c["v"] for c in c15[-5:]) / 5 <= vol_avg else 0.0
    pts["funding"] = 1.0 if not paying else 0.0
    pts["net_rr"] = 1.0 if net_rr >= 2.2 else 0.5
    pts["whales"] = 1.0 if whales.get(f"{coin}:{side}", 0) >= 2 else 0.0
    if oi_chg is not None:
        pts["oi"] = 1.0 if (oi_chg > 0.015) else 0.0
    score = sum(pts.values())
    if score < CFG["min_score"]:
        return None, f"score {score:.1f} < {CFG['min_score']} {pts}"

    sig = dict(coin=coin, side=side, setup=setup, entry=entry, sl=sl, tp1=tp1, tp2=tp2,
               stop_pct=stop_pct, net_rr=net_rr, score=score, pts=pts, rsi=r, atr=a,
               funding_hr=f_hr, oi_chg=oi_chg)
    blocked = learned_gate(sig)  # rules promoted by learn_loop.py after a walk-forward back-test
    if blocked:
        return None, blocked
    learned_exits(sig)  # exit targets promoted by research.py (entries unchanged)
    return sig, "ok"


# ----------------------------------------------------------------------------- learned rules (learn_loop.py)
LEARNED = Path(__file__).resolve().parent / "learned_rules.json"
_LEARNED = {"mt": None, "rules": []}


def learned_rules():
    """Rules promoted by learn_loop.py (walk-forward tested). Delete learned_rules.json to switch them all off."""
    try:
        mt = LEARNED.stat().st_mtime
    except OSError:
        return []
    if mt != _LEARNED["mt"]:
        try:
            _LEARNED["rules"] = [r for r in json.loads(LEARNED.read_text(encoding="utf-8")).get("rules", []) if isinstance(r, dict)]
        except Exception:
            _LEARNED["rules"] = []
        _LEARNED["mt"] = mt
    return _LEARNED["rules"]


def learned_gate(s):
    """Only tightens (can block a setup, never loosens a rule). Unknown rule ids are ignored."""
    for r in learned_rules():
        k = r.get("id")
        try:
            if k == "min_score" and s["score"] < float(r["value"]):
                return f"learned rule: score {s['score']:.1f} < {r['value']}"
            if k == "require_pt" and not (s["pts"].get(r["key"], 0) > 0):
                return f"learned rule: needs the {r['key']} point"
            if k == "min_net_rr" and s["net_rr"] < float(r["value"]):
                return f"learned rule: net R:R {s['net_rr']:.2f} < {r['value']}"
            if k == "min_stop_pct" and s["stop_pct"] < float(r["value"]):
                return f"learned rule: stop {s['stop_pct']*100:.2f}% < {float(r['value'])*100:.1f}%"
            if k == "side_min_score" and s["side"] == r["side"] and s["score"] < float(r["value"]):
                return f"learned rule: {s['side'].lower()} needs score {r['value']}+"
            if k == "side_off" and s["side"] == r["side"]:
                return f"learned rule: {s['side'].lower()}s are off"
            if k == "rsi_band" and ((s["side"] == "LONG" and s["rsi"] > float(r["long_max"])) or (s["side"] == "SHORT" and s["rsi"] < float(r["short_min"]))):
                return f"learned rule: RSI {s['rsi']:.0f} outside the learned band"
        except (KeyError, TypeError, ValueError):
            continue
    return None


def learned_exits(s):
    """Exit-target rule promoted by research.py (walk-forward + 3 splits + neighbouring params, after fees).
    Entries are unchanged (the net R:R filter above still uses CFG tp1_r/tp2_r); only where TP1/TP2 sit moves."""
    for r in learned_rules():
        if r.get("id") != "exit_targets":
            continue
        try:
            a, b = float(r["tp1_r"]), float(r["tp2_r"])
            if not (1.0 <= a <= 3.0 and a < b <= 6.0):
                continue
            d = 1 if s["side"] == "LONG" else -1
            R = abs(s["entry"] - s["sl"])
            s["tp1"], s["tp2"] = s["entry"] + d * a * R, s["entry"] + d * b * R
            s["exit_rule"] = f"learned exits {a:g}R/{b:g}R"
        except (KeyError, TypeError, ValueError):
            continue
    return s


# ----------------------------------------------------------------------------- state
def tier_of(eq):
    return 1 if eq < 250 else 2 if eq < 600 else 3


def open_position(p, st, eq):
    tier = tier_of(eq)
    risk_usd = eq * (p.get("risk_pct") or CFG["risk_pct"][tier])
    notional = risk_usd / p["stop_pct"]
    cap = eq * CFG["max_leverage"]
    used = sum(x["notional"] for x in st["open_positions"])
    cap = min(cap, eq * CFG["max_total_lev"] - used)
    notional = min(notional, cap)
    if notional < CFG["min_notional"]:
        return None, "notional below minimum after leverage caps"
    qty = notional / p["entry"]
    fee = notional * CFG["fee_side"]
    pos = dict(coin=p["coin"], side=p["side"], setup=p["setup"], entry=p["entry"], sl=p["sl"], sl_orig=p["sl"],
               tp1=p["tp1"], tp2=p["tp2"], qty=qty, qty_open=qty, notional=notional,
               risk_usd=round(notional * p["stop_pct"], 4), leverage=round(notional / eq, 2),
               entry_ts=int(time.time()), last_checked_ms=now_ms(), tp1_hit=False,
               realized=-fee, fees=fee, funding_paid=0.0, funding_hr=p["funding_hr"], score=round(p["score"], 2),
               pts=p["pts"], tp1_hit_ts=None,
               rationale=(f"{p['side']} {p['coin']} {p['setup']}: 1H trend aligned, RSI15 {p['rsi']:.0f}, "
                          f"ATR15 {p['atr']:.4g}, stop {p['stop_pct']*100:.2f}%, net R:R {p['net_rr']:.2f}, "
                          f"score {p['score']:.1f} {p['pts']}"))
    return pos, "opened"


def pnl_leg(pos, px, qty):
    d = 1 if pos["side"] == "LONG" else -1
    return d * (px - pos["entry"]) * qty - px * qty * CFG["fee_side"]


def close_leg(pos, px, qty, tag):
    pos["realized"] += pnl_leg(pos, px, qty)
    pos["fees"] = pos.get("fees", 0.0) + px * qty * CFG["fee_side"]
    pos["qty_open"] -= qty
    pos.setdefault("legs", []).append({"tag": tag, "px": px, "qty": qty})


def manage(pos, mids):
    """Walk 5m candles since the last check. Conservative: SL is assumed hit before TP in the same candle."""
    events = []
    try:
        cs = candles(pos["coin"], "5m", 300)
    except Exception as e:
        return events, f"candle fetch failed: {str(e)[:80]}"
    d = 1 if pos["side"] == "LONG" else -1
    slip = CFG["slip_side"]
    closed_by = None
    for c in cs:
        if c["T"] <= pos["last_checked_ms"]:
            continue
        r_unit = abs(pos["entry"] - pos.get("sl_orig", pos["sl"])) or None
        if r_unit:  # best / worst excursion in R, for the "why it lost" explainer
            fav = (c["h"] - pos["entry"]) if d == 1 else (pos["entry"] - c["l"])
            adv = (pos["entry"] - c["l"]) if d == 1 else (c["h"] - pos["entry"])
            pos["mfe_r"] = round(max(pos.get("mfe_r", 0.0), fav / r_unit), 3)
            pos["mae_r"] = round(max(pos.get("mae_r", 0.0), adv / r_unit), 3)
        hit_sl = c["l"] <= pos["sl"] if d == 1 else c["h"] >= pos["sl"]
        if hit_sl:
            px = pos["sl"] * (1 - slip * d)  # adverse slippage on stop fills
            close_leg(pos, px, pos["qty_open"], "BE" if pos["tp1_hit"] else "SL")
            closed_by = "BE_STOP" if pos["tp1_hit"] else "SL"
            break
        if not pos["tp1_hit"]:
            if (c["h"] >= pos["tp1"]) if d == 1 else (c["l"] <= pos["tp1"]):
                close_leg(pos, pos["tp1"], pos["qty"] * 0.5, "TP1")
                pos["tp1_hit"] = True
                pos["sl"] = pos["entry"]
                events.append(f"{pos['coin']} TP1 hit, 50% closed, SL->BE")
                continue
        else:
            if (c["h"] >= pos["tp2"]) if d == 1 else (c["l"] <= pos["tp2"]):
                close_leg(pos, pos["tp2"], pos["qty_open"], "TP2")
                closed_by = "TP2"
                break
    if cs:
        pos["last_checked_ms"] = max(pos["last_checked_ms"], cs[-1]["T"])
    if not closed_by and time.time() - pos["entry_ts"] > CFG["time_stop_h"] * 3600:
        px = float(mids.get(pos["coin"], pos["entry"])) * (1 - slip * d)
        close_leg(pos, px, pos["qty_open"], "TIME")
        closed_by = "TIME_STOP"
    if closed_by:
        apply_funding(pos)
        pos["closed_by"] = closed_by
    return events, closed_by


def apply_funding(pos):
    hold_h = (time.time() - pos["entry_ts"]) / 3600
    paying = (pos["side"] == "LONG") == (pos["funding_hr"] > 0)
    fund = abs(pos["funding_hr"]) * hold_h * pos["notional"] * (1 if paying else -1)
    pos["realized"] -= fund
    pos["funding_paid"] = fund


def btc_move(since_s):
    """BTC % change from a timestamp to now (market backdrop for the loss explainer). None on any failure."""
    try:
        n = now_ms()
        raw = api({"type": "candleSnapshot", "req": {"coin": "BTC", "interval": "5m", "startTime": int(since_s * 1000), "endTime": n}})
        if not raw:
            return None
        return round((float(raw[-1]["c"]) / float(raw[0]["o"]) - 1) * 100, 2)
    except Exception:
        return None


def finalize(pos, closed_by, st, cd, dry, log):
    """Book a fully closed position: balance, counters, cooldown, journal line."""
    pnl = pos["realized"]
    st["current_balance"] = round(st["current_balance"] + pnl, 4)
    st["closed_trades"] += 1
    win = pnl > 0
    st["wins" if win else "losses"] += 1
    st["total_pnl_usd"] = round(st["total_pnl_usd"] + pnl, 4)
    r_mult = pnl / pos["risk_usd"] if pos["risk_usd"] else 0.0
    if win:
        cd["consecutive_losses"] = 0
    else:
        cd["consecutive_losses"] += 1
        cd["last_loss_timestamp"] = int(time.time())
        if CFG.get("cooldown_enabled", True) and cd["consecutive_losses"] >= CFG["cooldown_losses"]:
            cd["cooldown_until"] = int(time.time() + CFG["cooldown_h"] * 3600)
    fees, fund = pos.get("fees", 0.0), pos.get("funding_paid", 0.0)
    est_slip = pos["notional"] * CFG["slip_side"] * 2
    # post-mortem tag (categories adapted from claude-trading-skills/signal-postmortem)
    hold_min = (time.time() - pos["entry_ts"]) / 60
    if closed_by == "TP2":
        pm = "TRUE_POSITIVE"
    elif closed_by == "BE_STOP":
        pm = "PARTIAL_WIN_THEN_GAVE_BACK" if pnl > 0 else "BREAKEVEN_AFTER_TP1"
    elif closed_by == "SL":
        pm = "FALSE_POSITIVE_FAST_STOP (entry timing/noise)" if hold_min <= 20 else "FALSE_POSITIVE_SEVERE"
    elif closed_by == "TIME_STOP":
        pm = "NO_FOLLOW_THROUGH"
    else:
        pm = "MANUAL_EXIT"
    rec = {"timestamp": int(time.time()), "entry_ts": pos["entry_ts"], "token": pos["coin"], "direction": pos["side"],
           "venue": "Hyperliquid perp (paper)", "entry_price": pos["entry"], "exit_price": pos["legs"][-1]["px"],
           "sl": pos.get("sl_orig"), "tp1": pos["tp1"], "tp2": pos["tp2"], "notional": round(pos["notional"], 2),
           "leverage": pos.get("leverage"), "risk_usd": pos["risk_usd"],
           "pnl_usd": round(pnl, 4), "gross_usd": round(pnl + fees + fund, 4), "fees_usd": round(fees, 4),
           "funding_usd": round(fund, 4), "est_slippage_usd": round(est_slip, 4),
           "pnl_pct": round(pnl / st["current_balance"] * 100, 3), "r_multiple": round(r_mult, 2),
           "hold_mins": int((time.time() - pos["entry_ts"]) / 60), "setup_type": pos["setup"],
           "self_audit_score": pos["score"], "outcome": "WIN" if win else "LOSS", "closed_by": closed_by,
           "legs": pos.get("legs", []), "pts": pos.get("pts"), "postmortem": pm,
           "why_it_worked_or_failed": pos["rationale"], "rule_adjustment": "",
           "mfe_r": pos.get("mfe_r"), "mae_r": pos.get("mae_r"), "btc_move_pct": btc_move(pos["entry_ts"])}
    if not dry:
        with open(JOURNAL, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        if not win:  # one compact lesson line per loser (the old file grew to 125 KB; keep it tiny)
            try:
                with open(LESSONS, "a", encoding="utf-8") as f:
                    f.write(f"- {time.strftime('%Y-%m-%d %H:%M')} {pos['side']} {pos['coin']} {pos['setup']} {closed_by} "
                            f"{r_mult:+.2f}R [{pm}] hold {hold_min:.0f}m score {pos['score']}\n")
            except Exception:
                pass
    log.append(f"CLOSED {pos['side']} {pos['coin']} via {closed_by}: {pnl:+.2f} USD ({r_mult:+.2f}R) -> balance {st['current_balance']:.2f}")


@contextlib.contextmanager
def use_account(name):
    """Point the module-level state paths at another paper account for the duration of the block."""
    global PORTFOLIO, COOLDOWN, JOURNAL, LESSONS
    old = (PORTFOLIO, COOLDOWN, JOURNAL, LESSONS)
    saved_cfg = dict(CFG)
    a = ACCOUNTS[name]
    PORTFOLIO, COOLDOWN, JOURNAL, LESSONS = a["portfolio"], a["cooldown"], a["journal"], a["lessons"]
    CFG.update(a.get("cfg", {}))
    try:
        yield
    finally:
        PORTFOLIO, COOLDOWN, JOURNAL, LESSONS = old
        CFG.clear()
        CFG.update(saved_cfg)


def blank_state():
    return {"challenge_name": "$100_to_$1000_compounding", "starting_balance": 100.0, "current_balance": 100.0,
            "target_balance": 1000.0, "tier": 1, "open_positions": [], "closed_trades": 0, "wins": 0, "losses": 0,
            "win_rate_pct": 0.0, "total_pnl_usd": 0.0, "total_pnl_pct": 0.0, "status": "ACTIVE"}


def refresh_stats(st):
    n = st["closed_trades"]
    st["win_rate_pct"] = round(100 * st["wins"] / n, 1) if n else 0.0
    st["total_pnl_pct"] = round(100 * st["total_pnl_usd"] / st["starting_balance"], 2)
    st["tier"] = tier_of(st["current_balance"])
    st["last_updated"] = time.strftime("%Y-%m-%d %H:%M")


def manage_account(name):
    """Mechanically manage SL / TP / time-stop for another account's open positions (runs inside the engine tick)."""
    out = []
    with use_account(name):
        st = load(PORTFOLIO, None)
        if not st or not st.get("open_positions"):
            return out
        cd = load(COOLDOWN, {"consecutive_losses": 0, "last_loss_timestamp": None, "cooldown_until": None, "halted_until": None})
        mids = api({"type": "allMids"})
        log, keep = [], []
        for pos in st["open_positions"]:
            ev, cb = manage(pos, mids)
            log += ev
            if not cb or cb.startswith("candle fetch"):
                keep.append(pos)
                continue
            finalize(pos, cb, st, cd, False, log)
        st["open_positions"] = keep
        refresh_stats(st)
        save(PORTFOLIO, st)
        save(COOLDOWN, cd)
        out = [f"[{name}] {l}" for l in log]
    return out


def close_all(acct="qwen"):
    """Emergency paper-close of every open position at the current mid (+ adverse slippage)."""
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 120:
        print("engine busy, retry in a few seconds")
        return
    LOCK.write_text(str(time.time()))
    try:
        with use_account(acct):
            st = load(PORTFOLIO, None) or blank_state()
            cd = load(COOLDOWN, {"consecutive_losses": 0})
            mids = api({"type": "allMids"})
            log = []
            for pos in st.get("open_positions", []):
                d = 1 if pos["side"] == "LONG" else -1
                px = float(mids.get(pos["coin"], pos["entry"])) * (1 - CFG["slip_side"] * d)
                close_leg(pos, px, pos["qty_open"], "MANUAL")
                apply_funding(pos)
                finalize(pos, "MANUAL", st, cd, False, log)
            st["open_positions"] = []
            refresh_stats(st)
            save(PORTFOLIO, st)
            save(COOLDOWN, cd)
        print("\n".join(log) if log else "no open positions")
    finally:
        LOCK.unlink(missing_ok=True)


def run(dry=False):
    t0 = time.time()
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 120:
        return
    if not dry:
        LOCK.write_text(str(time.time()))
    try:
        _run(dry, t0)
    finally:
        if not dry and LOCK.exists():
            LOCK.unlink()


def _run(dry, t0):
    st = load(PORTFOLIO, {})
    st.setdefault("starting_balance", 100.0)
    st.setdefault("target_balance", 1000.0)
    st.setdefault("current_balance", st["starting_balance"])
    st.setdefault("open_positions", [])
    for k in ("closed_trades", "wins", "losses"):
        st.setdefault(k, 0)
    st.setdefault("total_pnl_usd", 0.0)
    cd = load(COOLDOWN, {"consecutive_losses": 0, "last_loss_timestamp": None, "cooldown_until": None, "halted_until": None})
    log = []

    meta, ctxs = api({"type": "metaAndAssetCtxs"})
    names = [u["name"] for u in meta["universe"]]
    cmap = {n: c for n, c in zip(names, ctxs)}
    delisted = {u["name"] for u in meta["universe"] if u.get("isDelisted")}
    mids = {n: c.get("midPx") or c.get("markPx") for n, c in cmap.items()}

    # ---- 1. manage open positions
    still_open = []
    for pos in st["open_positions"]:
        ev, closed_by = manage(pos, mids)
        log += ev
        if not closed_by or closed_by.startswith("candle fetch"):
            still_open.append(pos)
            continue
        finalize(pos, closed_by, st, cd, dry, log)
    st["open_positions"] = still_open
    eq = st["current_balance"]

    # ---- 2. OI snapshot (builds the OI history that the public API does not provide)
    hist = load(OI_HIST, {})
    snap = {}
    for n, c in cmap.items():
        try:
            snap[n] = [float(c["openInterest"]) * float(c["markPx"]), float(c["markPx"])]
        except Exception:
            pass
    hist[str(int(time.time()))] = snap
    cutoff = time.time() - 4 * 3600
    hist = {k: v for k, v in hist.items() if int(k) >= cutoff}
    if not dry:
        save(OI_HIST, hist)

    def oi_change(coin):
        old = [k for k in hist if time.time() - int(k) >= 45 * 60]
        if not old or coin not in snap:
            return None
        o = hist[max(old, key=int)].get(coin)
        return None if not o or not o[0] else snap[coin][0] / o[0] - 1

    # ---- 3. entry gate
    blockers = []
    if st["current_balance"] <= st["starting_balance"] * 0.6:
        blockers.append("drawdown stop: equity <= 60% of start; manual review required")
    if CFG.get("cooldown_enabled", True) and cd.get("cooldown_until") and time.time() < cd["cooldown_until"]:
        blockers.append("cooldown after consecutive losses")
    if cd.get("halted_until") and time.time() < cd["halted_until"]:
        blockers.append("halted for review")
    if len(st["open_positions"]) >= CFG["max_open"]:
        blockers.append("max open positions")
    # account-level circuit breaker (structure from claude-trading-skills/drawdown-circuit-breaker,
    # thresholds scaled x3 because this account risks 3%/trade instead of ~1%)
    allj = [json.loads(x) for x in JOURNAL.read_text(encoding="utf-8").splitlines() if x.strip().startswith("{")] if JOURNAL.exists() else []
    closed_j = [x for x in allj if x.get("outcome") in ("WIN", "LOSS") and "r_multiple" in x]
    lt = time.localtime()
    week_start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - lt.tm_wday, 0, 0, 0, 0, 0, -1))
    month_start = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    for label, since, pct in (("rolling 24h", time.time() - 86400, CFG["rolling_loss_pct"]),
                              ("week-to-date", week_start, CFG["weekly_loss_pct"]),
                              ("month-to-date", month_start, CFG["monthly_loss_pct"])):
        loss = sum(x["pnl_usd"] for x in closed_j if x["timestamp"] >= since)
        if loss <= -pct * st["starting_balance"] if label != "rolling 24h" else loss <= -pct * eq:
            blockers.append(f"{label} realized loss limit hit ({loss:.2f} USD, limit {pct*100:.0f}%)")
    table = []
    opened = None
    if not blockers:
        # whale confluence (opens only, per-direction) - bonus, never a gate
        whales = {}
        live = load(LIVE, {})
        if time.time() - live.get("timestamp", 0) > 300 and not dry:
            try:
                subprocess.run([sys.executable, str(LAB / "fast_scanner.py")], timeout=25, capture_output=True)
                live = load(LIVE, {})
            except Exception:
                pass
        for k, w in live.get("whale_confluence", {}).items():
            whales[k] = len(w)

        uni = []
        for n, c in cmap.items():
            if ":" in n or n in delisted:
                continue
            try:
                vol, oi_usd = float(c["dayNtlVlm"]), float(c["openInterest"]) * float(c["markPx"])
                chg = abs(float(c["markPx"]) / float(c["prevDayPx"]) - 1)
            except Exception:
                continue
            if vol >= CFG["min_day_vol"] and oi_usd >= CFG["min_oi_usd"]:
                uni.append((n, vol, chg))
        uni.sort(key=lambda x: -x[1])
        pick = [u[0] for u in uni[:CFG["n_major"]]]
        rest = sorted(uni[CFG["n_major"]:], key=lambda x: -x[2])[:CFG["n_movers"]]
        pick += [u[0] for u in rest]
        open_coins = {p["coin"] for p in st["open_positions"]}
        dirs = [p["side"] for p in st["open_positions"]]

        def fetch(coin):
            try:
                return coin, candles(coin, "1h", 240), candles(coin, "15m", 80)
            except Exception as e:
                return coin, None, str(e)[:60]

        with ThreadPoolExecutor(max_workers=8) as ex:
            data = list(ex.map(fetch, set(pick) | {"BTC"}))
        dmap = {c: (a, b) for c, a, b in data}
        btc = trend_state(dmap["BTC"][0][-80:]) if dmap.get("BTC") and isinstance(dmap["BTC"][1], list) else "flat"
        btc4 = trend_4h(dmap["BTC"][0]) if dmap.get("BTC") and isinstance(dmap["BTC"][1], list) else None
        cands = []
        def mk_row(coin, status, code, reason, info=None):
            c = cmap.get(coin, {})
            try:
                m = dict(vol_24h=float(c["dayNtlVlm"]), oi_usd=float(c["openInterest"]) * float(c["markPx"]),
                         funding_8h=float(c["funding"]) * 8, chg_24h=float(c["markPx"]) / float(c["prevDayPx"]) - 1,
                         spread_note="n/a (perp mid)")
            except Exception:
                m = {}
            return {"ts": int(time.time()), "coin": coin, "status": status, "code": code, "result": reason,
                    "metrics": m, "whales_long": whales.get(f"{coin}:LONG", 0), "whales_short": whales.get(f"{coin}:SHORT", 0),
                    "detail": info or {}}

        def code_of(reason):
            for pre, code in (("insufficient", "NO_DATA"), ("1H trend flat", "TREND_FLAT"), ("4H trend not aligned", "TREND_4H"), ("long vs BTC", "BTC_FILTER"),
                              ("short vs BTC", "BTC_FILTER"), ("funding crowded", "FUNDING_CROWDED"),
                              ("stop too wide", "STOP_TOO_WIDE"), ("net R:R", "NET_RR_TOO_LOW"), ("score", "SCORE_TOO_LOW")):
                if reason.startswith(pre):
                    return code
            return "NO_TRIGGER" if "no 15m trigger" in reason else "OTHER"

        rows = {}
        for coin in pick:
            c1h, c15 = dmap[coin]
            if c1h is None:
                rows[coin] = mk_row(coin, "ERROR", "DATA_ERROR", f"candle fetch failed: {c15}")
                continue
            if coin in open_coins:
                rows[coin] = mk_row(coin, "SKIPPED", "ALREADY_OPEN", "position already open")
                continue
            info = {}
            setup, why = evaluate(coin, cmap[coin], c1h, c15, btc, whales, oi_change(coin), info, btc4)
            if setup:
                rows[coin] = mk_row(coin, "SKIPPED", "SIGNAL", f"SIGNAL {setup['side']} {setup['setup']} score {setup['score']:.1f}", info)
                rows[coin]["detail"]["signal"] = {k: setup[k] for k in ("side", "setup", "entry", "sl", "tp1", "tp2", "stop_pct", "net_rr", "score", "pts")}
                if dirs.count(setup["side"]) >= CFG["max_same_dir"]:
                    rows[coin].update(code="EXPOSURE_CAP", result=rows[coin]["result"] + " (skipped: max same-direction exposure)")
                    continue
                cands.append(setup)
            else:
                code = code_of(why)
                rows[coin] = mk_row(coin, "SKIPPED" if code in ("NO_TRIGGER",) else "FILTERED OUT", code, why, info)
        if cands:
            cands.sort(key=lambda s: (-s["score"], -s["net_rr"]))
            pos, why = open_position(cands[0], st, eq)
            if pos:
                st["open_positions"].append(pos)
                opened = pos
                rows[pos["coin"]].update(status="EXECUTED", code="EXECUTED", result="OPENED " + pos["rationale"])
                log.append(f"OPENED {pos['side']} {pos['coin']} @ {pos['entry']:.6g} SL {pos['sl']:.6g} TP1 {pos['tp1']:.6g} "
                           f"TP2 {pos['tp2']:.6g} size ${pos['notional']:.0f} ({pos['leverage']}x) risk ${pos['risk_usd']:.2f} | {pos['rationale']}")
            else:
                rows[cands[0]["coin"]].update(code="SIZE_CAP", result=f"signal rejected: {why}")
                log.append(f"signal {cands[0]['coin']} rejected: {why}")
            for extra in cands[1:]:
                rows[extra["coin"]].update(code="LOWER_RANK", result=rows[extra["coin"]]["result"] + " (lower-ranked than the entry taken this tick)")
        table = list(rows.values())
    else:
        table = [{"ts": int(time.time()), "coin": "*", "status": "SKIPPED", "code": "ENTRY_BLOCKED",
                  "result": "; ".join(blockers), "metrics": {}, "detail": {}}]

    # ---- 4. persist
    n_closed = st["closed_trades"]
    st["win_rate_pct"] = round(100 * st["wins"] / n_closed, 1) if n_closed else 0.0
    st["total_pnl_pct"] = round(100 * st["total_pnl_usd"] / st["starting_balance"], 2)
    st["tier"] = tier_of(st["current_balance"])
    st["last_updated"] = time.strftime("%Y-%m-%d %H:%M")
    mt = load(METRICS, {})
    mt.update({"updated": time.strftime("%Y-%m-%d %H:%M CET"), "total_ticks": mt.get("total_ticks", 0) + 1,
               "total_entries": mt.get("total_entries", 0) + (1 if opened else 0), "wins": st["wins"], "losses": st["losses"],
               "win_rate_pct": st["win_rate_pct"], "consecutive_losses": cd["consecutive_losses"],
               "cooldown_until": cd.get("cooldown_until"), "last_tick_ts": int(time.time()),
               "last_tick_result": "opened" if opened else ("blocked: " + "; ".join(blockers) if blockers else "no_trade"),
               "engine": "paper_engine v4", "notes": f"tick {time.time()-t0:.1f}s, {len(table)} evaluated"})
    if dry:
        print(f"[DRY] blockers={blockers} equity={eq:.2f} open={len(st['open_positions'])} btc_trend=n/a")
        for row in table:
            print(f"  {row['coin']:>8}  {row['result']}")
        for l in log:
            print(l)
        return
    save(PORTFOLIO, st)
    save(METRICS, mt)
    save(COOLDOWN, cd)
    save(EVAL_OUT, {"ts": int(time.time()), "blockers": blockers, "table": table, "open": len(st["open_positions"])})
    # decision history for the dashboard feed (keep the last ~3000 rows)
    try:
        with open(DECISIONS, "a", encoding="utf-8") as f:
            for row in table:
                f.write(json.dumps(row) + "\n")
        lines = DECISIONS.read_text(encoding="utf-8").splitlines()
        if len(lines) > 3500:
            DECISIONS.write_text("\n".join(lines[-3000:]) + "\n", encoding="utf-8")
    except Exception:
        pass
    if log:  # empty stdout = silent for `hermes cron --no-agent`
        print("\n".join(log))


def report():
    st, mt = load(PORTFOLIO, {}), load(METRICS, {})
    ev = load(EVAL_OUT, {})
    rows = [json.loads(x) for x in JOURNAL.read_text(encoding="utf-8").splitlines() if x.startswith("{")] if JOURNAL.exists() else []
    tr = [r for r in rows if r.get("outcome") in ("WIN", "LOSS") and r.get("timestamp", 0) > 1797614600 - 0]
    tr = [r for r in tr if "r_multiple" in r]
    avg_r = sum(r["r_multiple"] for r in tr) / len(tr) if tr else 0.0
    print(f"Balance ${st.get('current_balance')} (start ${st.get('starting_balance')}, target ${st.get('target_balance')})")
    print(f"Closed {st.get('closed_trades')} | W {st.get('wins')} L {st.get('losses')} | win rate {st.get('win_rate_pct')}% | avg R {avg_r:+.2f} | PnL ${st.get('total_pnl_usd')}")
    print(f"Open positions: {len(st.get('open_positions', []))}")
    for p in st.get("open_positions", []):
        print(f"  {p['side']} {p['coin']} @ {p['entry']:.6g} SL {p['sl']:.6g} TP1 {p['tp1']:.6g} TP2 {p['tp2']:.6g} ${p['notional']:.0f}")
    print(f"Ticks {mt.get('total_ticks')} | last: {mt.get('last_tick_result')}")
    for r in tr[-15:]:
        print(f"  {r['direction']} {r['token']} {r['closed_by']} {r['pnl_usd']:+.2f} ({r['r_multiple']:+.2f}R) score {r['self_audit_score']}")
    if ev:
        print("Last evaluation:")
        for row in ev.get("table", []):
            print(f"  {row['coin']:>8}  {row['result']}")


if __name__ == "__main__":
    if "--report" in sys.argv:
        report()
    elif "--close-all" in sys.argv:
        close_all(sys.argv[sys.argv.index("--account") + 1] if "--account" in sys.argv else "qwen")
    else:
        run(dry="--dry" in sys.argv)
