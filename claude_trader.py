#!/usr/bin/env python3
"""Claude's discretionary paper desk (Hyperliquid perps, paper money only).

My own rules (NOT Qwen's) - paper money only, started $100 -> $1,000 challenge, same fee/slippage/funding model as Qwen so P&L is comparable:
  risk per trade scales with conviction: 0.5% (conv 1) ... 2% (conv 9+); capped at 2% until 20 trades have closed
  trend rule: trade WITH the 4H trend; a counter-trend trade needs --counter "reversal evidence" and is capped at 1% risk
  <=5 open, <=5x leverage per position, <=6x total | stop 0.4-10% | min net R:R 1.3 | 48h time stop
  3 losses in a row -> 6h cooldown | loss limits 12% day / 22% week / 35% month | hard halt at -40% equity
  Free to use any setup (fades, breakouts, pullbacks, news); every trade needs a written thesis.
Entries are MY discretionary calls (thesis required). Exits (SL, TP1 -> breakeven, TP2, 12h time stop) are
mechanical and managed by the engine's cron tick (paper_engine.manage_account), so positions are protected
even when no Claude session is running.

Commands:
  scan                                   ranked market snapshot to base a decision on
  open  COIN LONG|SHORT --sl P --tp1 P --tp2 P --thesis "..." [--conviction 1-10]
  close COIN|--all [--reason "..."]      manual paper exit at current mid
  status                                 balance, open positions, stats
  note  "text" [--kind PASS|NOTE|REVIEW] [--coin X]    desk note shown on the dashboard
  manage                                 run SL/TP management now
"""
import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_engine as e  # noqa: E402

ACC = "claude"
NOTES = e.LAB / "claude_notes.jsonl"
CFG = e.CFG


def note(kind, text, coin=None):
    with open(NOTES, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": int(time.time()), "kind": kind, "coin": coin, "text": text}) + "\n")


def acquire():
    for _ in range(60):
        if not e.LOCK.exists() or time.time() - e.LOCK.stat().st_mtime > 120:
            e.LOCK.write_text(str(time.time()))
            return
        time.sleep(0.5)
    sys.exit("engine tick is running; retry in a few seconds")


def release():
    e.LOCK.unlink(missing_ok=True)


def universe(ctxs, names, n=24):
    rows = []
    for nm, c in zip(names, ctxs):
        if ":" in nm:
            continue
        try:
            vol, oi = float(c["dayNtlVlm"]), float(c["openInterest"]) * float(c["markPx"])
        except Exception:
            continue
        if vol >= CFG["min_day_vol"] and oi >= CFG["min_oi_usd"]:
            rows.append((nm, vol, c))
    rows.sort(key=lambda r: -r[1])
    return rows[:n]


def cmd_scan(_):
    meta, ctxs = e.api({"type": "metaAndAssetCtxs"})
    names = [u["name"] for u in meta["universe"]]
    uni = universe(ctxs, names)
    live = e.load(e.LIVE, {})
    whales = {k: len(v) for k, v in live.get("whale_confluence", {}).items()}

    def pull(r):
        try:
            return r[0], e.candles(r[0], "1h", 240), e.candles(r[0], "15m", 80)
        except Exception:
            return r[0], None, None

    with ThreadPoolExecutor(max_workers=8) as ex:
        data = {c: (a, b) for c, a, b in ex.map(pull, uni)}
    print(f"{'coin':>7} {'px':>10} {'24h%':>6} {'fund8h%':>8} {'4H':>5} {'1H':>5} {'rsi1h':>5} {'rsi15':>5} {'atr15%':>6} {'atr1h%':>6} "
          f"{'24hHi':>9} {'24hLo':>9} {'vol$M':>6} {'wh L/S':>6}")
    for nm, vol, c in uni:
        a, b = data[nm]
        if not a or not b or len(a) < 220 or len(b) < 60:
            continue
        px = float(c["markPx"])
        chg = (px / float(c["prevDayPx"]) - 1) * 100
        tr4 = e.trend_4h(a)
        a = a[-80:]
        tr = e.trend_state(a)
        r1, r15 = e.rsi([x["c"] for x in a]), e.rsi([x["c"] for x in b])
        a15, a1 = e.atr(b) / px * 100, e.atr(a) / px * 100
        hi, lo = max(x["h"] for x in a[-24:]), min(x["l"] for x in a[-24:])
        print(f"{nm:>7} {px:>10.6g} {chg:>+6.1f} {float(c['funding'])*800:>8.4f} {tr4:>5} {tr:>5} {r1:>5.0f} {r15:>5.0f} {a15:>6.2f} {a1:>6.2f} "
              f"{hi:>9.6g} {lo:>9.6g} {vol/1e6:>6.1f} {whales.get(nm+':LONG',0)}/{whales.get(nm+':SHORT',0)}")


def account_blockers(st, cd):
    out = []
    if cd.get("cooldown_until") and time.time() < cd["cooldown_until"]:
        out.append("cooldown after 2 consecutive losses")
    if len(st["open_positions"]) >= CFG["max_open"]:
        out.append("max open positions")
    rows = [json.loads(x) for x in e.JOURNAL.read_text(encoding="utf-8").splitlines() if x.startswith("{")] if e.JOURNAL.exists() else []
    closed = [r for r in rows if r.get("outcome") in ("WIN", "LOSS")]
    lt = time.localtime()
    wk = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - lt.tm_wday, 0, 0, 0, 0, 0, -1))
    mo = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    for label, since, pct in (("24h", time.time() - 86400, CFG["rolling_loss_pct"]), ("week", wk, CFG["weekly_loss_pct"]), ("month", mo, CFG["monthly_loss_pct"])):
        loss = sum(r["pnl_usd"] for r in closed if r["timestamp"] >= since)
        if loss <= -pct * st["starting_balance"]:
            out.append(f"{label} loss limit hit ({loss:.2f})")
    if st["current_balance"] <= st["starting_balance"] * 0.6:
        out.append("drawdown stop (equity <= 60% of start)")
    return out


def cmd_open(a):
    side = a.side.upper()
    coin = a.coin
    acquire()
    try:
        with e.use_account(ACC):
            st = e.load(e.PORTFOLIO, None) or e.blank_state()
            cd = e.load(e.COOLDOWN, {"consecutive_losses": 0, "last_loss_timestamp": None, "cooldown_until": None, "halted_until": None})
            bl = account_blockers(st, cd)
            if bl:
                sys.exit("BLOCKED: " + "; ".join(bl))
            if any(p["coin"] == coin for p in st["open_positions"]):
                sys.exit(f"{coin} already open")
            if [p["side"] for p in st["open_positions"]].count(side) >= CFG["max_same_dir"]:
                sys.exit("BLOCKED: max same-direction exposure")
            meta, ctxs = e.api({"type": "metaAndAssetCtxs"})
            names = [u["name"] for u in meta["universe"]]
            if coin not in names:
                sys.exit(f"unknown coin {coin}")
            c = ctxs[names.index(coin)]
            vol, oi = float(c["dayNtlVlm"]), float(c["openInterest"]) * float(c["markPx"])
            if vol < CFG["min_day_vol"] or oi < CFG["min_oi_usd"]:
                sys.exit(f"BLOCKED: illiquid (24h vol ${vol/1e6:.1f}M, OI ${oi/1e6:.1f}M)")
            mid = float(c.get("midPx") or c["markPx"])
            d = 1 if side == "LONG" else -1
            entry = mid * (1 + d * CFG["slip_side"])
            sl, tp1, tp2 = a.sl, a.tp1, a.tp2
            if not (d * (entry - sl) > 0 and d * (tp1 - entry) > 0 and d * (tp2 - tp1) > 0):
                sys.exit(f"bad levels for {side}: need SL < entry < TP1 < TP2 (reverse for SHORT). entry~{entry:.6g}")
            R = abs(entry - sl)
            stop_pct = R / entry
            if not CFG["min_stop_pct"] <= stop_pct <= CFG["max_stop_pct"]:
                sys.exit(f"BLOCKED: stop {stop_pct*100:.2f}% outside {CFG['min_stop_pct']*100:.1f}-{CFG['max_stop_pct']*100:.0f}%")
            r1, r2 = abs(tp1 - entry) / R, abs(tp2 - entry) / R
            f_hr = float(c.get("funding", 0))
            paying = (side == "LONG" and f_hr > 0) or (side == "SHORT" and f_hr < 0)
            cost_pct = 2 * (CFG["fee_side"] + CFG["slip_side"]) + (abs(f_hr) * CFG["assumed_hold_h"] if paying else 0)
            cost_r = cost_pct / stop_pct
            net_rr = (0.5 * r1 + 0.5 * r2 - cost_r) / (1 + cost_r)
            if net_rr < CFG["min_net_rr"]:
                sys.exit(f"BLOCKED: net R:R {net_rr:.2f} < {CFG['min_net_rr']} (TP1 {r1:.2f}R, TP2 {r2:.2f}R, friction {cost_r:.2f}R)")
            h1 = e.candles(coin, "1h", 240)
            t4 = e.trend_4h(h1)
            aligned = t4 == ("up" if side == "LONG" else "down")
            counter = not aligned
            if counter and not a.counter:
                sys.exit(f"BLOCKED: {side} fights the 4H trend ({t4}). Trade with the 4H trend, or pass --counter \"reversal evidence\" "
                         f"(then risk is capped at 1%).")
            with open(e.JOURNAL, "a", encoding="utf-8"):
                pass
            rows_j = [json.loads(x) for x in e.JOURNAL.read_text(encoding="utf-8").splitlines() if x.startswith("{")] if e.JOURNAL.exists() else []
            n_closed = sum(1 for r in rows_j if r.get("outcome") in ("WIN", "LOSS"))
            risk = 0.005 + (min(float(a.conviction), 9) - 1) * (0.015 / 8)  # 0.5% .. 2%
            if n_closed < 20:
                risk = min(risk, 0.02)
            if counter:
                risk = min(risk, 0.01)
            setup = dict(coin=coin, side=side, setup=a.setup, entry=entry, sl=sl, tp1=tp1, tp2=tp2, stop_pct=stop_pct,
                         net_rr=net_rr, risk_pct=risk, score=float(a.conviction), pts={"conviction": float(a.conviction)}, rsi=0.0, atr=0.0,
                         funding_hr=f_hr, oi_chg=None)
            eq = st["current_balance"]
            pos, why = e.open_position(setup, st, eq)
            if not pos:
                sys.exit("BLOCKED: " + why)
            pos["rationale"] = a.thesis + (f" [COUNTER-4H: {a.counter}]" if counter else f" [4H {t4}]")
            st["open_positions"].append(pos)
            e.refresh_stats(st)
            e.save(e.PORTFOLIO, st)
            note("TRADE", f"{side} {coin} @ {entry:.6g} SL {sl:.6g} TP1 {tp1:.6g} TP2 {tp2:.6g} | {a.thesis}", coin)
            print(f"OPENED {side} {coin} @ {entry:.6g}  SL {sl:.6g}  TP1 {tp1:.6g} ({r1:.2f}R)  TP2 {tp2:.6g} ({r2:.2f}R)  "
                  f"size ${pos['notional']:.0f} ({pos['leverage']}x)  risk ${pos['risk_usd']:.2f}  net R:R {net_rr:.2f}")
    finally:
        release()


def cmd_close(a):
    acquire()
    try:
        with e.use_account(ACC):
            st = e.load(e.PORTFOLIO, None) or e.blank_state()
            cd = e.load(e.COOLDOWN, {"consecutive_losses": 0})
            mids = e.api({"type": "allMids"})
            log, keep = [], []
            for pos in st["open_positions"]:
                if not (a.all or pos["coin"] == a.coin):
                    keep.append(pos)
                    continue
                d = 1 if pos["side"] == "LONG" else -1
                px = float(mids.get(pos["coin"], pos["entry"])) * (1 - CFG["slip_side"] * d)
                e.close_leg(pos, px, pos["qty_open"], "MANUAL")
                e.apply_funding(pos)
                e.finalize(pos, "MANUAL", st, cd, False, log)
                if a.reason:
                    note("NOTE", f"closed {pos['coin']} manually: {a.reason}", pos["coin"])
            st["open_positions"] = keep
            e.refresh_stats(st)
            e.save(e.PORTFOLIO, st)
            e.save(e.COOLDOWN, cd)
            print("\n".join(log) if log else "nothing to close")
    finally:
        release()


def cmd_status(_):
    with e.use_account(ACC):
        st = e.load(e.PORTFOLIO, None) or e.blank_state()
        mids = e.api({"type": "allMids"}) if st["open_positions"] else {}
        print(f"Claude desk: balance ${st['current_balance']:.2f} | closed {st['closed_trades']} (W {st['wins']} / L {st['losses']}) "
              f"| realized ${st['total_pnl_usd']:+.2f}")
        for p in st["open_positions"]:
            d = 1 if p["side"] == "LONG" else -1
            mk = float(mids.get(p["coin"], p["entry"]))
            u = p["realized"] + d * (mk - p["entry"]) * p["qty_open"]
            print(f"  {p['side']} {p['coin']} entry {p['entry']:.6g} mark {mk:.6g} uPnL {u:+.2f} | SL {p['sl']:.6g} TP1 {p['tp1']:.6g}"
                  f"{' (hit)' if p['tp1_hit'] else ''} TP2 {p['tp2']:.6g} | {p['rationale'][:90]}")


def cmd_note(a):
    note(a.kind, a.text, a.coin)
    print("noted")


def cmd_manage(_):
    acquire()
    try:
        out = e.manage_account(ACC)
        print("\n".join(out) if out else "nothing to do")
    finally:
        release()


if __name__ == "__main__":
    # The discretionary desk is retired: it can no longer open trades. Account files are kept for the record.
    print("Claude's desk is stopped. Nothing was opened.")
    sys.exit(0)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("scan").set_defaults(fn=cmd_scan)
    o = sp.add_parser("open")
    o.add_argument("coin"); o.add_argument("side", choices=["LONG", "SHORT", "long", "short"])
    o.add_argument("--sl", type=float, required=True); o.add_argument("--tp1", type=float, required=True)
    o.add_argument("--tp2", type=float, required=True); o.add_argument("--thesis", required=True)
    o.add_argument("--conviction", type=float, default=6.0)
    o.add_argument("--setup", default="discretionary", choices=["pullback", "breakout", "fade", "trend", "news", "discretionary"])
    o.add_argument("--counter", default="", help="required reversal evidence when trading against the 4H trend")
    o.set_defaults(fn=cmd_open)
    c = sp.add_parser("close")
    c.add_argument("coin", nargs="?"); c.add_argument("--all", action="store_true"); c.add_argument("--reason", default="")
    c.set_defaults(fn=cmd_close)
    sp.add_parser("status").set_defaults(fn=cmd_status)
    n = sp.add_parser("note")
    n.add_argument("text"); n.add_argument("--kind", default="NOTE", choices=["PASS", "NOTE", "REVIEW"]); n.add_argument("--coin")
    n.set_defaults(fn=cmd_note)
    sp.add_parser("manage").set_defaults(fn=cmd_manage)
    args = ap.parse_args()
    if args.cmd == "close" and not (args.all or args.coin):
        sys.exit("give a COIN or --all")
    args.fn(args)

