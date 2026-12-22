#!/usr/bin/env python3
"""The sprint account: 100 to 1000 euro in 14 days, on paper. The patient account's signals and orders, but much bolder. A test next to the main account; every file it writes lives in sprint_account/.
Paper only: public prices, no keys, no orders.
Differences to the patient account: risk 5% per trade, 10% when it is behind the plan (main: 2%), up to 10x per trade but never more than the exchange allows for the coin, one trade per direction (two at most), no pause after losses.
Until 22 December 2026 it held up to 5 trades, 4 the same way: four shorts lost together, 21% in one evening. In 12 separate 14-day races not used to choose the rule, one per direction ended at 90 on average instead of 79: smaller losses, no profit.
Under 10 euro it is broke: the run is written down and a new one starts with 100 euro. After 14 days everybody starts again.
The odds are poor. Worked out for the older, wider limits: with the one-year test results of these rules about 2 in 100 runs reach the goal and 11 go broke; if the first 25 live trades of the main account were typical, 19 in 100 reach it."""
import json, os, sys, time
from pathlib import Path
CODE = Path(__file__).resolve().parent; HOME = Path(os.environ.get("SPRINT_ACCOUNT_DIR") or CODE / "sprint_account"); os.environ["PATIENT_ACCOUNT_DIR"] = str(HOME)
sys.path.insert(0, str(CODE))
import patient_account as p  # noqa: E402
e = p.e; R0 = e.load(CODE / "race.json", dict(start=1797958800, days=14)); RACE0, RACE_DAYS, START, GOAL, BROKE, CALM, BOLD = R0["start"], R0["days"], 100.0, 1000.0, 10.0, .05, .10  # the race is the same as in stocks/day.py
e.CFG.update(max_leverage=10.0, max_total_lev=20.0, max_open=2, max_same_dir=1, min_notional=5.0, rolling_loss_pct=99.0, weekly_loss_pct=99.0, monthly_loss_pct=99.0, review_after=10 ** 9)
blank = e.blank_state; e.blank_state = lambda: dict(blank(), starting_balance=1.0)  # the engine stops buying below 60% of this number; here only "broke" ends a run
RUNS = HOME / "runs.json"; caps = {}
def race(now): n = max(0, int((now - RACE0) // (RACE_DAYS * 86400))); d = max(0.0, (now - RACE0) / 86400 - n * RACE_DAYS); return n + 1, d, START * (GOAL / START) ** (d / RACE_DAYS)
def cap(coin):
    if not caps: caps.update({c["name"]: c["maxLeverage"] for c in e.api({"type": "meta"})["universe"]})
    return min(10.0, caps.get(coin, 3))
engine_open = p.main_open
def bold_open(o, st, eq):
    risk = BOLD if eq < .98 * race(time.time())[2] else CALM; old = e.CFG["max_leverage"]
    try: e.CFG["max_leverage"] = cap(o["coin"]); return engine_open(dict(o, risk_pct=risk), st, eq)
    finally: e.CFG["max_leverage"] = old
p.main_open = bold_open
def renew(now):
    """A new run when the money is gone or the 14 days are over. Open trades of a finished race are closed at the present price first."""
    R = e.load(RUNS, None) or dict(race=race(now)[0], added=0.0, runs=[], start=int(now)); st = e.load(e.PORTFOLIO, None)
    over = R["race"] != race(now)[0]
    if st:
        mids = e.api({"type": "allMids"}) if st["open_positions"] else {}; w = p.worth(st, mids)
        if over or w < BROKE:
            R["runs"].append(dict(run=len(R["runs"]) + 1, start=R["start"], end=int(now), left=round(w, 2), trades=st["closed_trades"], why="the 14 days are over" if over else "broke")); e.save(e.PORTFOLIO, e.blank_state()); e.save(p.ORDERS, []); R["start"] = int(now)
            m = e.load(e.METRICS, {}); m["total_entries"] = 0; e.save(e.METRICS, m)
    R["race"] = race(now)[0]; e.save(RUNS, R); return R
def compare(now):
    st = e.load(e.PORTFOLIO, None) or e.blank_state(); n, d, pace = race(now); w = p.worth(st, e.api({"type": "allMids"})); R = e.load(RUNS, {})
    return dict(ts=int(now), equity=round(w, 2), closed=st["closed_trades"], won=st["wins"], open=len(st["open_positions"]), waiting=len(e.load(p.ORDERS, [])), leverage=round(sum(x["notional"] for x in st["open_positions"]) / max(w, 1), 1), race=n, day=round(d, 1), pace=round(pace, 2), runs=R.get("runs", [])[-6:], run=len(R.get("runs", [])) + 1, start=R.get("start"))
def tick():
    HOME.mkdir(exist_ok=True); import shutil
    if not e.LEARNED.exists() and (CODE / "learned_rules.json").exists(): shutil.copy2(CODE / "learned_rules.json", e.LEARNED)
    renew(time.time()); [print(x) for x in p.fill_waiting()]; e.run(); e.save(HOME / "compare.json", compare(time.time()))
if __name__ == "__main__":
    if "--report" in sys.argv: print(json.dumps(compare(time.time()), indent=1))
    else: tick()
