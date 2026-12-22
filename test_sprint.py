"""The sprint account with made-up prices and a private folder."""
import os, tempfile, time
os.environ["SPRINT_ACCOUNT_DIR"] = tempfile.mkdtemp(); import sprint_account as s
e, p = s.e, s.p; now = time.time(); s.caps.update(BTC=40, AAA=5, BBB=3); D = 86400
assert e.PORTFOLIO.parent == s.HOME and s.HOME != s.CODE and p.ORDERS.parent == s.HOME and s.HOME.name != "patient_account"
o = lambda c, stop=.02: dict(coin=c, side="LONG", setup="t", entry=100.0, sl=98.0, tp1=104, tp2=108, stop_pct=stop, net_rr=2, score=6, pts={}, rsi=50, atr=1, funding_hr=0)
real = s.race; s.race = lambda t: (1, 5, 100.0); f = lambda *a: p.main_open(*a)[0]; assert abs(f(o("BTC"), e.blank_state(), 100)["notional"] - 250) < .01 and abs(f(o("BTC"), e.blank_state(), 90)["notional"] - 450) < .01, "bolder when behind"
assert f(o("BBB", .01), e.blank_state(), 90)["notional"] <= 270.01 and f(o("BTC", .005), e.blank_state(), 90)["notional"] <= 900.01 and e.CFG["max_leverage"] == 10; s.race = real
assert (e.CFG["max_open"], e.CFG["max_same_dir"]) == (2, 1), "one trade per direction: four shorts at once were one bet"
assert real(s.RACE0)[2] == 100 and abs(real(s.RACE0 + 7 * D)[2] - 316.23) < .01 and real(s.RACE0 + 15 * D)[0] == 2
import sys; sys.path.insert(0, str(s.CODE / "stocks")); import day; assert (day.RACE0, day.RACE_DAYS) == (s.RACE0, s.RACE_DAYS), "both markets must run the same race"
e.api = lambda q: {"AAA": "90"}; st = e.blank_state(); st["current_balance"] = 50.0; e.save(e.PORTFOLIO, st); R = s.renew(now); assert not R["runs"] and st["current_balance"] > st["starting_balance"] * .6
pos = f(o("AAA"), dict(st), 90); st["open_positions"] = [pos]; e.save(e.PORTFOLIO, st); assert s.renew(now)["runs"][0]["why"] == "broke"; z = e.load(e.PORTFOLIO, {}); assert z["current_balance"] == 100 and not z["open_positions"]
z["current_balance"] = 400.0; e.save(e.PORTFOLIO, z); R = s.renew(s.RACE0 + 15 * D); assert R["runs"][1]["left"] == 400 and "14 days" in R["runs"][1]["why"] and R["race"] == 2 and s.compare(now)["run"] == 3
print("ALL TESTS PASSED")
