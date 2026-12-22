"""Puts one fault at a time into a copy of the real files; the watchdog must notice each, and must be quiet without a fault."""
import json, os, shutil, sys, tempfile, time
from pathlib import Path
L = Path(__file__).resolve().parent; T = Path(tempfile.mkdtemp()); os.environ["WATCH_LAB"] = str(T); import watch as w; w.prices = lambda *a: dict(state="ok", text=""); w.time.sleep = lambda s: None
NOW = 1_800_000_000; now = NOW
def put(p, x): f = T / p; f.parent.mkdir(parents=True, exist_ok=True); f.write_text("\n".join(json.dumps(r) for r in x) if p.endswith("l") else json.dumps(x), encoding="utf-8")
def pos(**k): return {**dict(coin="AAA", side="LONG", entry=100.0, sl=98.0, notional=100, qty_open=1.0, realized=-.05, entry_ts=now - 3600, last_checked_ms=(now - 200) * 1000), **k}
def world():
    for d in ("", "fast_account/", "patient_account/"):
        put(d + "paper_portfolio.json", dict(starting_balance=100, current_balance=101.5, closed_trades=2, open_positions=[pos()])); put(d + "performance_metrics.json", dict(last_tick_ts=now - 60, total_entries=3)); put(d + "trade_journal.jsonl", [dict(r_multiple=1.2, pnl_usd=2.5), dict(r_multiple=-.5, pnl_usd=-1.0)])
    for d in ("btc50", "btc50s"): put(d + "/state.json", dict(ts=now - 3600, equity=100))
    acc = lambda **k: {**dict(cash=80.0, equity=101.0, peak=101, realized=0.0, closed=0, won=0, positions={"KO": dict(qty=1.0, mark=21.0, cost=20.0, opened=now - 60, seen=now - 60)}), **k}
    put("stocks/state.json", dict(ts=now - 60, market_open=True, planned=time.strftime("%Y-%m-%d", time.localtime(now - 86400)), market=dict(skipped={}), accounts=dict(trend=acc(cash=0.0, park=dict(qty=1.0, mark=80.0, cost=80.0)), swing=acc(), learner=acc()))); put("stocks/journal.jsonl", [dict(account=k, sym="KO", what="buy") for k in ("trend", "swing", "learner")]); put("stocks/news.json", dict(ts=now - 60)); put("stocks/day.json", dict(ts=now - 60, balance=101.0, equity=101.0, trades=1, won=1, stopped=None, positions={"KO": dict(size=8, opened=now - 60, hold=5)}, team=dict(quick=dict(balance=98.0, equity=98.0, trades=1, won=0, positions={"KO": dict(size=8, opened=now - 60, hold=5)})))); put("stocks/day_journal.jsonl", [dict(pnl=1.0), dict(pnl=-2.0, who="quick")]); put("stocks/brain.json", dict(ts=now - 60, results=dict(stocks=5, crypto=5))); put("stocks/brain_skills.json", dict(ran=now - 3600)); put("sprint_account/compare.json", dict(ts=now - 60, equity=105.0, closed=1, won=1, run=2)); put("sprint_account/runs.json", dict(start=now - 7200)); put("sprint_account/paper_portfolio.json", dict(current_balance=105.0, closed_trades=1, open_positions=[dict(coin="BTC", leverage=5.0)])); put("sprint_account/trade_journal.jsonl", [dict(r_multiple=-1, pnl_usd=-90.0, timestamp=now - 9000), dict(r_multiple=1, pnl_usd=5.0, timestamp=now - 600)]); put("stocks/coin_day.json", dict(ts=now - 60, balance=101.0, equity=101.0, trades=1, won=1, stopped=None, positions={"BTC": dict(size=3000, opened=now - 60, hold=5)})); put("stocks/coin_journal.jsonl", [dict(pnl=1.0)])
R = lambda: {c["id"]: c for c in w.round_(now, {"AAA": 101.0, "BTC": 1})["checks"]}
world(); r = R(); assert all(c["state"] == "ok" for c in r.values()), r; n = 0
def fault(i, state, p, f):
    global n
    world(); x = json.loads((T / p).read_text()); f(x); put(p, x); r = R(); assert r[i]["state"] == state, (i, r[i]); assert all(c["state"] == "ok" for k, c in r.items() if k != i), r; n += 1; print("noticed:", r[i]["text"])
for i, d in (("main", ""), ("fast", "fast_account/"), ("patient", "patient_account/")):
    P = d + "paper_portfolio.json"
    fault(i, "problem", d + "performance_metrics.json", lambda x: x.update(last_tick_ts=now - 9000)); fault(i, "problem", P, lambda x: x.update(current_balance=110)); fault(i, "problem", P, lambda x: x.update(closed_trades=5))
P = "paper_portfolio.json"; O = "open_positions"
fault("main", "problem", P, lambda x: x[O].__setitem__(0, pos(sl=103.0, last_checked_ms=(now - 1200) * 1000))); fault("main", "problem", P, lambda x: x[O].__setitem__(0, pos(entry_ts=now - 14 * 3600))); fault("main", "problem", P, lambda x: x[O].__setitem__(0, pos(notional=900)))
fault("main", "problem", P, lambda x: x[O].append(pos())); fault("main", "attention", "performance_metrics.json", lambda x: x.update(total_entries=9))
S = "stocks/state.json"; A = lambda k, **z: (lambda x: x["accounts"][k].update(z))
fault("stocks", "problem", S, lambda x: x.update(ts=now - 4000)); fault("stocks", "problem", S, A("swing", equity=140)); fault("stocks", "problem", S, A("trend", realized=3.0)); fault("stocks", "problem", S, A("learner", positions={}, cash=101.0)); fault("stocks", "problem", S, A("swing", peak=200)); fault("stocks", "problem", S, lambda x: x.update(learn_error="boom")); fault("stocks", "problem", S, lambda x: x.update(planned="2026-01-05"))
fault("news", "attention", "stocks/news.json", lambda x: x.update(ts=now - 9000)); fault("btc50", "problem", "btc50/state.json", lambda x: x.update(ts=now - 200000))
Y = "stocks/day.json"; Z = "stocks/coin_day.json"
fault("coinday", "problem", Z, lambda x: x.update(ts=now - 900)); fault("coinday", "problem", Z, lambda x: x.update(balance=120)); fault("coinday", "problem", Z, lambda x: x["positions"]["BTC"].update(size=5000))
fault("sprint", "problem", "sprint_account/compare.json", lambda x: x.update(ts=now - 6000)); fault("sprint", "problem", "sprint_account/paper_portfolio.json", lambda x: x.update(current_balance=140.0)); fault("sprint", "problem", "sprint_account/paper_portfolio.json", lambda x: x["open_positions"][0].update(leverage=25)); fault("sprint", "problem", "sprint_account/compare.json", lambda x: x.update(equity=2.0))
fault("brain", "problem", "stocks/brain.json", lambda x: x.update(ts=now - 3600)); fault("brain", "attention", "stocks/brain_skills.json", lambda x: x.update(ran=now - 300000)); fault("day", "problem", Y, lambda x: x["team"]["quick"].update(balance=90.0)); fault("day", "problem", Y, lambda x: x["team"]["quick"]["positions"]["KO"].update(size=900));
fault("day", "problem", Y, lambda x: x.update(ts=now - 900)); fault("day", "problem", Y, lambda x: x.update(balance=120)); fault("day", "problem", Y, lambda x: x["positions"]["KO"].update(size=700)); fault("day", "problem", Y, lambda x: x["positions"]["KO"].update(opened=now - 9000)); fault("day", "problem", Y, lambda x: x.update(balance=0.0, equity=0.0, added=-101.0))
world(); (T / P).write_text("{half"); assert R()["main"]["state"] == "problem"; shutil.rmtree(T); print(f"ALL TESTS PASSED, {n + 1} faults noticed")
