"""The patient account's waiting orders, with made-up candles and a private folder."""
import os, tempfile, sys, time, json
from pathlib import Path
os.environ["PATIENT_ACCOUNT_DIR"] = tempfile.mkdtemp(); import patient_account as p; e = p.e; NOW = e.now_ms(); M = 60_000
def sig(side="LONG", coin="AAA"): d = 1 if side == "LONG" else -1; return dict(coin=coin, side=side, setup="t", entry=100.0, sl=100 - d * 2, tp1=100 + d * 4, tp2=100 + d * 8, stop_pct=.02, net_rr=2, score=7, pts={}, rsi=50, atr=1, funding_hr=0)
def C(*lh, start=-20): return [dict(t=NOW + (start + 5 * i) * M, T=NOW + (start + 5 * i + 5) * M - 1, o=100, l=l, h=h, c=100, v=1) for i, (l, h) in enumerate(lh)]
def go(cs, side="LONG", placed=-21, st=None):
    e.save(e.PORTFOLIO, st or e.blank_state()); e.save(p.ORDERS, [dict(sig(side), placed_ms=NOW + placed * M)]); e.candles = lambda *a: cs; p.fill_waiting(); return e.load(e.PORTFOLIO, {})["open_positions"], e.load(p.ORDERS, [])
P, O = go(C((100.5, 101), (99.99, 101))); assert not P and len(O) == 1, "a touch is not a fill"
P, O = go(C((100.5, 101), (99.9, 101))); assert len(P) == 1 and not O and P[0]["entry"] == 100 and abs(P[0]["fees"] - P[0]["notional"] * .00015) < 1e-9 and abs(P[0]["notional"] - 100) < 1e-6 and P[0]["realized"] == -P[0]["fees"], P
P, O = go(C((99, 100.01)), "SHORT"); assert not P
P, O = go(C((99, 100.1)), "SHORT"); assert len(P) == 1
P, O = go(C((100.5, 101)), placed=-60); assert not P and not O, "an old order must lapse"
P, O = go(C((99.9, 101)), placed=-70); assert not P, "filled after its 45 minutes"
full = e.blank_state(); full["open_positions"] = [dict(coin=c, side="LONG", notional=10) for c in "XY"]; P, O = go(C((99, 101)), st=full); assert len(P) == 2, "too many in one direction"
go(C((99.9, 101))); st = e.load(e.PORTFOLIO, {}); pos = st["open_positions"][0]; e.candles = lambda *a: C((100.5, 101), (97, 101)); pos["last_checked_ms"] = NOW - 16 * M; _, why = e.manage(pos, {}); assert why == "SL"
p.main_evaluate = lambda *a, **k: (dict(sig("LONG"), stop_pct=.01), "ok"); e.save(p.ORDERS, []); p.direction = lambda: -1; assert p.evaluate("AAA", {}, [], [dict(c=50.0)])[0] is None
p.direction = lambda: 1; s = p.evaluate("AAA", {}, [], [dict(c=50.0)])[0]; assert s["entry"] == 50 and s["sl"] == 49 and s["tp1"] == 52 and s["tp2"] == 54; assert e.open_position(s, {}, 100)[0] is None and len(e.load(p.ORDERS, [])) == 1 and p.evaluate("AAA", {}, [], [dict(c=50.0)])[0] is None
import btc50s_account as b; b.selftest(); assert e.PORTFOLIO.parent != p.CODE; print("ALL TESTS PASSED")
