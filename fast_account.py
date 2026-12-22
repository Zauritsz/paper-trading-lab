#!/usr/bin/env python3
"""The fast paper account: the same entries, sizing, fees and bookkeeping as paper_engine.py, with exits that read the chart.
A test next to the main account, never a replacement: every file it writes lives in fast_account/, its lock included.
Paper only: public prices, no keys, no orders.

Exits, on top of the normal stop, 2R / 4R targets and an 8 h limit (main account: 12 h), checked on each closed 15m candle:
  FADED        at least 0.7R in profit and the close is back across the 9-candle average: take the profit
  CHART_BROKE  losing for 30+ minutes and the close is more than half an ATR past the 20-candle average: get out before the stop
Back-test, last 40% of 51 days, after fees: 117.5 from 100, against 156.6 for the main rules. It is faster, not proven better.

  python fast_account.py            one tick (waits until the main engine has had its turn at the exchange's request limit)
  python fast_account.py --report   both accounts since this one started
"""
import json, os, shutil, sys, time
from pathlib import Path

CODE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("FAST_ACCOUNT_DIR") or CODE / "fast_account")
if HOME.resolve() == CODE:
    sys.exit("the fast account may not share the main account's folder")
os.environ["TRADING_LAB_DIR"] = str(HOME)  # before the import: paper_engine builds every path from it
sys.path[:0] = [str(CODE), str(CODE / "pylib")]
import paper_engine as e  # noqa: E402

RULES = dict(hold_h=8.0, fade_r=0.7, cut_atr=0.5, cut_after_h=0.5)
GAP, MAX_WAIT, LATEST = 75, 170, 235  # seconds after the main tick: earliest start, longest wait, latest start of a scan
e.CFG["time_stop_h"] = RULES["hold_h"]
e.LIVE = CODE / "live_candidates.json"  # whale list, read only: the main engine keeps it fresh
e.LEARNED = HOME / "learned_rules.json"  # the copy frozen at the start
main_manage = e.manage


def chart_exit(pos, cs):
    """Reason to leave after the newest closed 15m candle, or None. cs = closed 15m candles, oldest first."""
    b = cs[-1]
    if len(cs) < 60 or b["T"] <= max(pos["entry_ts"] * 1000, pos.get("chart_ms", 0)):
        return None
    pos["chart_ms"] = b["T"]
    cl, d = [c["c"] for c in cs], 1 if pos["side"] == "LONG" else -1
    r = d * (b["c"] - pos["entry"]) / abs(pos["entry"] - pos["sl_orig"])
    if r >= RULES["fade_r"] and d * (b["c"] - e.ema(cl, 9)[-1]) < 0:
        return "FADED"
    if r < 0 and b["T"] / 1000 - pos["entry_ts"] >= RULES["cut_after_h"] * 3600 - 60 and d * (e.ema(cl, 20)[-1] - b["c"]) > RULES["cut_atr"] * e.atr(cs):
        return "CHART_BROKE"
    return None


def manage(pos, mids):
    events, closed = main_manage(pos, mids)  # stop, targets and time limit first, exactly like the main account
    if closed:
        return events, closed
    try:
        why = chart_exit(pos, e.candles(pos["coin"], "15m", 120))
    except Exception as ex:
        return events + [f"{pos['coin']} chart not read: {str(ex)[:60]}"], None
    if not why:
        return events, None
    d = 1 if pos["side"] == "LONG" else -1
    e.close_leg(pos, float(mids.get(pos["coin"]) or pos["entry"]) * (1 - e.CFG["slip_side"] * d), pos["qty_open"], why)
    e.apply_funding(pos)
    pos["closed_by"] = why
    return events, why


e.manage = manage


def worth(st, mids):
    """Balance plus what the open positions would bring now."""
    v = st.get("current_balance", 100.0)
    for p in st.get("open_positions", []):
        v += p["realized"] + e.pnl_leg(p, float(mids.get(p["coin"]) or p["entry"]), p["qty_open"])
    return round(v, 4)


def main_state():
    return json.loads((CODE / "paper_portfolio.json").read_text(encoding="utf-8"))


def setup():
    """First run: freeze the learned rules, so the test does not change half-way, and note where the main account stood."""
    HOME.mkdir(exist_ok=True)
    if (HOME / "start.json").exists():
        return
    if (CODE / "learned_rules.json").exists():
        shutil.copy2(CODE / "learned_rules.json", HOME / "learned_rules.json")
    e.save(HOME / "start.json", dict(ts=int(time.time()), main_worth=worth(main_state(), e.api({"type": "allMids"})), rules=RULES))


def main_age():
    try:
        return time.time() - json.loads((CODE / "performance_metrics.json").read_text(encoding="utf-8"))["last_tick_ts"]
    except Exception:
        return GAP


def tick():
    t = time.time()
    while (main_age() < GAP or LATEST < main_age() <= 900) and time.time() - t < MAX_WAIT:  # let it finish, or let it go first
        time.sleep(3)
    if GAP <= main_age() <= LATEST or main_age() > 900:  # over 15 minutes: the main engine is off, nothing to give way to
        setup()
        e.run()
        e.save(HOME / "compare.json", dict(compare(), ts=int(time.time()), since=json.loads((HOME / "start.json").read_text(encoding="utf-8"))["ts"]))
    # otherwise the main engine is late: leave this turn out; the next one walks the missed candles


def compare():
    s, mids = json.loads((HOME / "start.json").read_text(encoding="utf-8")), e.api({"type": "allMids"})
    J = lambda p: [r for r in map(json.loads, filter(str.strip, p.read_text(encoding="utf-8").splitlines())) if "r_multiple" in r and r.get("entry_ts", 0) >= s["ts"]] if p.exists() else []
    out = {}
    for k, st, path, start in (("fast", e.load(e.PORTFOLIO, {}), e.JOURNAL, 100.0), ("main", main_state(), CODE / "trade_journal.jsonl", s["main_worth"])):
        r = J(path); h = sorted(x["hold_mins"] for x in r)
        out[k] = dict(change_pct=round(100 * (worth(st, mids) / start - 1), 2), closed=len(r), won=sum(x["outcome"] == "WIN" for x in r), hold_mins=h[len(h) // 2] if h else None, open=len(st.get("open_positions", [])))
    return out


if __name__ == "__main__":
    if "--report" in sys.argv:
        print(json.dumps(compare(), indent=1))
    else:
        tick()
