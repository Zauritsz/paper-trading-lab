#!/usr/bin/env python3
"""The patient paper account: the main account's signals, but made cheaper and pickier. A test next to the main account; every file it writes lives in patient_account/.
Paper only: public prices, no keys, no orders.
Against the main rules: (1) it waits up to 45 minutes for the price to come to it instead of paying to jump in, (2) it only trades in the direction of Bitcoin's 50-day trend, (3) its stop is at least 2% away, so costs weigh less.
Back-test, 355 days, average per trade after costs: main rules -0.066R, these rules +0.036R +-0.038. Better than the main rules, NOT proven to make money (cost_research.py).
Every run also recalculates the second slow Bitcoin account (btc50s_account.py)."""
import json, os, sys, time
from pathlib import Path
CODE = Path(__file__).resolve().parent; HOME = Path(os.environ.get("PATIENT_ACCOUNT_DIR") or CODE / "patient_account")
if HOME.resolve() == CODE: sys.exit("the patient account may not share the main account's folder")
os.environ["TRADING_LAB_DIR"] = str(HOME)  # before the import: paper_engine builds every path from it
sys.path[:0] = [str(CODE), str(CODE / "pylib")]
import paper_engine as e  # noqa: E402
WAIT_MS, THROUGH, MAKER, MIN_STOP = 45 * 60_000, .0002, .00015, .02
e.LIVE = CODE / "live_candidates.json"; e.LEARNED = HOME / "learned_rules.json"; ORDERS = HOME / "waiting.json"
main_evaluate, main_open = e.evaluate, e.open_position
def direction():
    """1 when Bitcoin's last finished day closed above its 50-day average, -1 below, 0 when that is not known."""
    s = e.load(CODE / "btc50" / "state.json", {}); return 0 if time.time() - s.get("ts", 0) > 13 * 3600 else 1 if s["in_market"] else -1
def evaluate(coin, ctx, c1h, c15, *a, **k):
    s, why = main_evaluate(coin, ctx, c1h, c15, *a, **k)
    if not s: return s, why
    d = 1 if s["side"] == "LONG" else -1
    if direction() != d: return None, "against Bitcoin's 50-day trend"
    if any(o["coin"] == coin for o in e.load(ORDERS, [])): return None, "an order is already waiting"
    px = c15[-1]["c"]; s["stop_pct"] = max(s["stop_pct"], MIN_STOP); R = px * s["stop_pct"]; s.update(entry=px, sl=px - d * R, tp1=px + d * 2 * R, tp2=px + d * 4 * R); return s, why
def place(p, st, eq):
    O = e.load(ORDERS, []); O.append(dict(p, placed_ms=e.now_ms())); e.save(ORDERS, O); return None, f"waiting order at {p['entry']:.6g} for 45 minutes"
def fill_waiting():
    """A waiting order counts as filled only when the price traded THROUGH it. The stop can already be hit in that same candle."""
    O = e.load(ORDERS, []); keep = []; log = []
    if not O: return log
    st = e.load(e.PORTFOLIO, None) or e.blank_state()
    for o in O:
        d = 1 if o["side"] == "LONG" else -1
        try: cs = [c for c in e.candles(o["coin"], "5m", 24) if c["T"] > o["placed_ms"] and c["t"] < o["placed_ms"] + WAIT_MS]
        except Exception: keep.append(o); continue  # no prices now: look again next time, the missed candles are walked then
        hit = next((c for c in cs if (c["l"] < o["entry"] * (1 - THROUGH) if d == 1 else c["h"] > o["entry"] * (1 + THROUGH))), None)
        if not hit:
            if e.now_ms() < o["placed_ms"] + WAIT_MS + 300_000: keep.append(o)
            continue
        P = st["open_positions"]
        if len(P) >= e.CFG["max_open"] or any(p["coin"] == o["coin"] for p in P) or sum(p["side"] == o["side"] for p in P) >= e.CFG["max_same_dir"]: continue
        pos, why = main_open(o, st, st["current_balance"])
        if not pos: continue
        pos["fees"] = pos["notional"] * MAKER; pos["realized"] = -pos["fees"]; pos["entry_ts"] = max(o["placed_ms"], hit["t"]) // 1000; pos["last_checked_ms"] = hit["t"]; P.append(pos); log.append(f"FILLED {o['side']} {o['coin']} @ {o['entry']:.6g}")
        m = e.load(e.METRICS, {}); m["total_entries"] = m.get("total_entries", 0) + 1; e.save(e.METRICS, m)
    e.save(e.PORTFOLIO, st); e.save(ORDERS, keep); return log
e.evaluate, e.open_position = evaluate, place
def worth(st, mids): return round(st.get("current_balance", 100.0) + sum(p["realized"] + e.pnl_leg(p, float(mids.get(p["coin"]) or p["entry"]), p["qty_open"]) for p in st.get("open_positions", [])), 4)
def age(p, k):
    try: return time.time() - json.loads((CODE / p).read_text(encoding="utf-8"))[k]
    except Exception: return 1e9
def compare():
    s, mids = e.load(HOME / "start.json", {}), e.api({"type": "allMids"}); out = {}
    for k, st, path, start in (("patient", e.load(e.PORTFOLIO, {}), e.JOURNAL, 100.0), ("main", e.load(CODE / "paper_portfolio.json", {}), CODE / "trade_journal.jsonl", s["main_worth"])):
        r = [x for x in map(json.loads, filter(str.strip, path.read_text(encoding="utf-8").splitlines())) if "r_multiple" in x and x.get("entry_ts", 0) >= s["ts"]] if path.exists() else []
        out[k] = dict(change_pct=round(100 * (worth(st, mids) / start - 1), 2), closed=len(r), won=sum(x["outcome"] == "WIN" for x in r), open=len(st.get("open_positions", [])))
    return dict(out, ts=int(time.time()), since=s["ts"], waiting=len(e.load(ORDERS, [])))
def tick():
    HOME.mkdir(exist_ok=True); t = time.time()
    while min(age("performance_metrics.json", "last_tick_ts"), age("fast_account/compare.json", "ts")) < 60 and time.time() - t < 150: time.sleep(3)  # the exchange allows only so many questions a minute
    if not (HOME / "start.json").exists():
        import shutil
        if (CODE / "learned_rules.json").exists(): shutil.copy2(CODE / "learned_rules.json", HOME / "learned_rules.json")
        e.save(HOME / "start.json", dict(ts=int(time.time()), main_worth=worth(e.load(CODE / "paper_portfolio.json", {}), e.api({"type": "allMids"}))))
    [print(x) for x in fill_waiting()]; e.run(); e.save(HOME / "compare.json", compare())
if __name__ == "__main__":
    if "--report" in sys.argv: print(json.dumps(compare(), indent=1))
    else:
        try: tick()
        finally:
            import btc50s_account
            if age("btc50s/state.json", "ts") > 6 * 3600: btc50s_account.main()
