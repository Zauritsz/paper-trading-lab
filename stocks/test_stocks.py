"""Tests with made-up prices and a private folder; the last one replays real history against the research code."""
import os, sys, tempfile, time, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent)); REAL = Path(__file__).resolve().parent / "cache" / "daily.pkl"
os.environ["STOCKS_DIR"] = tempfile.mkdtemp()
import broker, data, engine as e, learn, news, risk, strategy
strategy.RULES['trend']['park'] = False  # the older tests check the stock part alone; t_park* switch it on
e.STOPS = [e.HOME / "STOP"]; DAY = 86400; T0 = 1767623400  # Monday 5 Jan 2026, 14:30 UTC
def series(c, vol=0): return [{"t": T0 + (i - len(c)) * DAY, "o": x, "h": x * 1.0004, "l": x * .9996, "c": x, "v": 1} for i, x in enumerate(c)]
up = [100 + i * .2 for i in range(260)]
def live(p, now, op=T0): return {"price": p, "ts": now - 30, "open": op, "close": op + 23400}
def world(**x): return {"SPY": {"bars": series(up), "live": live(152, T0 + 600)}, **{k: {"bars": series(v)} for k, v in x.items()}}
def t_entry_and_fill():
    s = e.load(); e.make_plan(s, T0 + 600, world(AAA=up, BBB=up[:-1] + [100])); a = s["accounts"]["trend"]; assert [o["sym"] for o in a["orders"]["buy"]] == ["AAA"], a
    e.fill(s, None, T0 + 600, quote=lambda x: live(152, T0 + 600)); p = a["positions"]["AAA"]; assert abs(p["cost"] - 20) < 1e-9 and p["price"] > 152 and abs(a["cash"] - 80) < 1e-9
    e.fill(s, None, T0 + 900, quote=lambda x: live(152, T0 + 900)); assert abs(a["cash"] - 80) < 1e-9, "filled twice"
    e.mark(s, T0 + 900, {"AAA": live(170, T0 + 900)}); assert 102 < a["equity"] < 102.5; return s
def t_exit():
    s = t_entry_and_fill(); a = s["accounts"]["trend"]; e.make_plan(s, T0 + DAY + 600, world(AAA=up[:-1] + [120])); assert a["orders"]["sell"], a["orders"]
    e.fill(s, None, T0 + DAY + 600, quote=lambda x: live(120, T0 + DAY + 600)); assert not a["positions"] and a["closed"] == 1 and a["won"] == 0 and a["realized"] < 0; assert abs(a["cash"] - 100 - a["realized"]) < 1e-9
def t_split_dividend():
    s = t_entry_and_fill(); a = s["accounts"]["trend"]; p = a["positions"]["AAA"]; q, m, c = p["qty"], p["mark"], a["cash"]; D = {"AAA": {"split": [(T0 + DAY, 4.0)], "div": [(T0 + DAY, .5)]}}
    e.corporate(s, D); assert abs(p["qty"] - 4 * q) < 1e-9 and abs(p["mark"] - m / 4) < 1e-9 and a["cash"] > c; c = a["cash"]; e.corporate(s, D); assert a["cash"] == c and abs(p["qty"] - 4 * q) < 1e-9, "counted twice"
def t_weak_market():
    s = e.load(); w = world(AAA=up); w["SPY"]["bars"] = series(up[::-1]); e.make_plan(s, T0 + 600, w); assert not s["accounts"]["trend"]["orders"]["buy"]
def t_limits():
    a = e.fresh(); n = T0 + 600; q = live(100, n); ok = lambda **k: risk.why_no_buy(**{**dict(acc=a, money=20, quote=q, last_close=100, now=n), **k})
    assert ok() is None and ok(stop=True) and ok(money=30) and ok(money=101) and ok(last_close=80) and ok(quote={"price": 100, "ts": n - 9999})
    a["equity"] = 93; assert "daily" in ok(money=10); a.update(day_start=93, peak=140); assert "30%" in ok(money=10)
def t_hours():
    assert risk.market_open(live(1, T0 + 600), T0 + 600) and not risk.market_open(live(1, T0 + 60), T0 + 60) and not risk.market_open(live(1, T0 + 23500), T0 + 23500)
    assert not risk.market_open({"price": 1, "ts": T0 - DAY, "open": T0, "close": T0 + 23400}, T0 + 3600), "a holiday counted as open"
def t_unfinished_day(): b = series(up) + [{"t": T0, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]; assert len(e.finished(b, live(1, T0 + 600), T0 + 600)) == 260 and len(e.finished(b, live(1, T0 + 26000), T0 + 26000)) == 261
def t_bad_data():
    assert data.bad(series(up[:100])) and data.bad(series(up[:-1] + [10])) and not data.bad(series(up)); s = e.load(); w = world(AAA=up[:-1] + [10], CCC=up); w["DDD"] = {"error": "x"}; e.make_plan(s, T0 + 600, w); assert set(s["market"]["skipped"]) == {"AAA", "DDD"}
def t_missed_exit():
    s = t_entry_and_fill(); a = s["accounts"]["trend"]; w = world(AAA=up); n = T0 + 4 * DAY; c = up + [151, 130, 152.5, 153]
    for x in ("AAA", "SPY"): w[x]["bars"] = [{"t": T0 + (i - 260) * DAY, "o": v, "h": v * 1.0004, "l": v * .9996, "c": v, "v": 1} for i, v in enumerate(c if x == "AAA" else up + [152] * 4)]
    e.make_plan(s, n + 600, w); assert a["orders"]["sell"] and "PC was off" in a["orders"]["sell"][0]["why"], a["orders"]
def with_park(f):
    def g():
        strategy.RULES["trend"]["park"] = True
        try: f()
        finally: strategy.RULES["trend"]["park"] = False
    return g
def total(a, px): return a["cash"] + sum(p["qty"] * px for p in a["positions"].values()) + (a["park"]["qty"] * px if a.get("park") else 0)
@with_park
def t_park_and_fund_stock():
    s = e.load(); q = lambda x: live(152, T0 + 600); e.make_plan(s, T0 + 600, world(CCC=up[:-1] + [100])); a = s["accounts"]["trend"]; e.fill(s, None, T0 + 600, quote=q); assert a["park"]["sym"] == "SPY" and a["cash"] == 0
    e.fill(s, None, T0 + 900, quote=q); assert abs(a["park"]["cost"] - 100) < 1e-9, "parked twice"; e.mark(s, T0, {}); assert 99.9 < a["equity"] < 100
    a["orders"]["buy"] = [{"sym": "AAA", "why": "t", "close": 152}]; e.fill(s, None, T0 + 900, quote=q); p = a["positions"]["AAA"]; assert abs(p["cost"] - a["equity"] / 5) < 1e-6 and a["cash"] >= -1e-9 and 99.8 < total(a, 152) < 100, (a, total(a, 152))
@with_park
def t_park_switches_to_bonds():
    s = e.load(); q = lambda x: live(152, T0 + 600); a = s["accounts"]["trend"]; e.make_plan(s, T0 + 600, world(AAA=up)); e.fill(s, None, T0 + 600, quote=q); assert a["park"]["sym"] == "SPY" and "AAA" in a["positions"]
    w = world(AAA=up); w["SPY"]["bars"] = series(up[::-1]); e.make_plan(s, T0 + 700, w); e.fill(s, None, T0 + 700, quote=lambda x: live(152, T0 - 9000)); assert a["park"]["sym"] == "SPY", "traded on an old price"
    e.fill(s, None, T0 + 700, quote=q); assert a["park"]["sym"] == "IEF" and "AAA" in a["positions"] and 99.7 < total(a, 152) < 100
@with_park
def t_park_stops_with_emergency_stop():
    s = e.load(); e.make_plan(s, T0 + 600, world(CCC=up[:-1] + [100])); e.STOPS[0].write_text("x")
    try: e.fill(s, None, T0 + 600, quote=lambda x: live(152, T0 + 600)); assert not s["accounts"]["trend"].get("park")
    finally: e.STOPS[0].unlink()
def t_park_not_a_stock(): assert not set(e.PARK) & set(e.UNI)
def wipe(): [p.unlink(missing_ok=True) for p in (learn.MEM, learn.SH, learn.LES, news.F)]
def say(now, **t): news.F.write_text(json.dumps({"ts": now, "stocks": {x: dict(tone=v, why="w", ts=now, newest=now - 60, headlines=[]) for x, v in t.items()}}))
q_ = lambda p, now, prev=150: (lambda L: {x: dict(live(p, now), prev=prev) for x in L})
def t_chart_signal_followed_and_learned():
    wipe(); w = world(AAPL=up, BA=up[:-1] + [100]); s = e.load(); e.make_plan(s, T0 + 600, w); assert "learn_error" not in s, s.get("learn_error"); assert set(learn.book()["new"]) == {"trend|AAPL"}
    learn.session({}, lambda L: {"AAPL": live(152, T0 - 9000)}, T0 + 600); assert not learn.book()["open"], "used an old price"
    learn.session({}, q_(152, T0 + 600), T0 + 600); b = learn.book()["open"]["trend|AAPL"]["bucket"]; assert b == "new high, no news"; n = T0 + DAY; w = world(AAPL=up); w["SPY"]["live"] = live(152, n + 600)
    for x in ("AAPL", "SPY"): w[x]["bars"] = series(up) + [{"t": T0, "o": 152, "h": 152, "l": 120, "c": 120 if x == "AAPL" else 152, "v": 1}]
    w["AAPL"]["split"] = [(T0 + 1000, 2.0)]; e.make_plan(s, n + 600, w); d = learn.session({}, q_(60, n + 600), n + 600)[2]; assert len(d) == 1 and abs(d[0]["result_pct"] - 100 * (120 * .9995 / 152 / 1.0005 - 1)) < .01, d
    assert len(learn.memory()[b]) == 1 and not learn.session({}, q_(60, n + 700), n + 700)[2], "counted twice"; wipe()
def t_news_trade():
    wipe(); n = T0 + 600; say(n, AAPL=2, BA=-2, KO=0); s, b, _ = learn.session({}, q_(152, n), n); assert [x[0] for x in b] == ["AAPL"] and b[0][2] == "news" and set(learn.book()["open"]) == {"news|AAPL", "news|BA"}, b
    assert not learn.session({}, q_(152, n + 300), n + 300)[1], "the same news bought twice"; P = {"AAPL": dict(kind="news", price=152, day=learn.day(n), tone=1)}
    f = lambda p, t: [w for _, w in learn.session(P, q_(p, t), t)[0]]; assert not f(150, n + 600) and f(144, n + 900) == ["down 5%"]; say(n + 1000, AAPL=-1); assert "turned bad" in f(152, n + 1000)[0]; wipe(); say(n + 3 * DAY, KO=0); assert "three" in f(152, n + 3 * DAY)[0] and not f(152, n + 2 * DAY); wipe()
def t_old_news_ignored():
    wipe(); n = T0 + 600; say(n - 6000, AAPL=2); assert not learn.session({}, q_(152, n), n)[1]; say(n, AAPL=2); j = news.read(); j["stocks"]["AAPL"]["newest"] = n - 80 * 3600; news.F.write_text(json.dumps(j)); assert not learn.session({}, q_(152, n), n)[1]; say(n, AAPL=2); assert not learn.session({}, q_(170, n), n)[1], "bought after a 13% jump"; wipe()
def t_learns_to_stop_and_return():
    b = "good news, price up"; g = "bad news, price down"; v = lambda x, k=b: learn.verdict({k: [[r, 0] for r in x]}, k)[0]; assert v([]) and v([-.01] * 19) and not v([-.01] * 20) and v([-.01] * 20 + [.03] * 20) and not v([], g) and not v([.01] * 5, g) and v([.01, .02] * 15, g)
    r = learn.rank({b: [[.01, 0]] * 30, "very good news, price up": [[-.01, 0]] * 30}, [("very good news, price up", 0, "BA", "news", ""), (b, 0, "KO", "news", ""), ("short dip, no news", 0, "KO", "swing", "")]); assert [x[0] for x in r] == ["KO"], r
def t_learner_account():
    wipe(); s = e.load(); e.make_plan(s, T0 + 600, world(AAPL=up)); a = s["accounts"]["learner"]; assert a["orders"]["buy"][0]["kind"] == "trend"; e.fill(s, None, T0 + 600, quote=lambda x: live(152, T0 + 600)); assert a["positions"]["AAPL"]["kind"] == "trend" and abs(a["positions"]["AAPL"]["cost"] - 10) < 1e-9
    e.make_plan(s, T0 + DAY + 600, world(AAPL=up[:-1] + [120])); assert a["orders"]["sell"]; a["positions"]["AAPL"]["kind"] = "news"; e.make_plan(s, T0 + DAY + 600, world(AAPL=up[:-1] + [120])); assert not a["orders"]["sell"], "a chart rule sold a news trade"; wipe()
def t_broken_learning_never_stops_trading():
    wipe(); learn.SH.write_text("{broken"); learn.MEM.write_text("{broken"); s = e.load(); e.make_plan(s, T0 + 600, world(AAPL=up)); assert s["learn_error"] and s["accounts"]["trend"]["orders"]["buy"]; wipe()
def t_news_answers():
    p = news.parse; assert p('x {"tone": 2, "why": "a"}')["tone"] == 2 and all(p(x) is None for x in ("", "2", '{"tone": 3}', '{"tone": "2"}', '{"tone": true}', '{"why": 1}', "{broken}"))
def t_weekdays(): assert learn.weekdays("2026-12-18", "2026-12-21") == 1 and learn.weekdays("2026-12-21", "2026-12-24") == 3 and learn.weekdays("2026-12-21", "2026-12-21") == 0
def t_new_account_joins():
    s = e.load(); del s["accounts"]["learner"]; s["planned"] = "x"; e.save(s); s = e.load(); assert s["accounts"]["learner"]["cash"] == 100 and s["planned"] is None; e.F.unlink()
def t_paper_only():
    try: broker.connect("live"); assert 0
    except SystemExit: pass
if __name__ == "__main__":
    bad = 0
    for n, f in list(globals().items()):
        if n.startswith("t_"):
            try: f(); print("ok  ", n[2:])
            except Exception as x: bad += 1; print("FAIL", n[2:], repr(x)[:300])
    print("ALL TESTS PASSED" if not bad else f"{bad} FAILED"); sys.exit(bool(bad))
