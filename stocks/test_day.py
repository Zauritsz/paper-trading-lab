"""The day trader with made-up minutes and a private folder."""
import os, random, sys, tempfile
os.environ["STOCKS_DIR"] = tempfile.mkdtemp(); import day as d
T = 1797949800; END = T + 23400; d.UNI = ["AAA", "BBB"]
def mk(n, now, **x): return {k: dict(t=[now - 60 * (len(v) - 1 - i) for i in range(len(v))], c=v, start=T, end=END) for k, v in dict(SPY=[100 + i * .01 for i in range(40)], **x).items()}
flat = [100.0] * 40; up = flat + [100.2]; now = T + 3000; L = []; log = lambda **k: L.append(k)
TEAM, STYLES = d.TEAM, d.STYLES; d.TEAM, d.STYLES, d.HOLDS = {"steady": dict(style="")}, {"": STYLES[""]}, STYLES[""][2]  # first the steady trader alone
K = d.skills; four = [v for v in K.originals() if v["id"] in ("breakout", "snap back", "trend after a pause", "news")]; _st = d.step; d.step = lambda *a, **k: _st(*a, **{"V": four, **k}); I = lambda c, **z: K.look(c, z)
assert K.look(up, {}, four) == [("breakout", 1)] and K.look(flat + [99.8], {}, four) == [("breakout", -1)] and not I(flat) and not I(up[-20:]) and ("snap back", -1) in I(flat + [101]) and ("news", 1) in I(up, tone=2) and ("news", 1) not in I(up, tone=-2)
rise = [100 + i * .03 for i in range(60)]; assert ("opening range", 1) in I([100, 101] * 15 + [100.5] * 5 + [101.1]) and ("opening range", 1) not in I([100, 101] * 15 + [100.5, 101.2, 101.1, 101.3])
assert ("stronger than the market", 1) in I(rise, spy=[100.0] * 60) and ("stronger than the market", 1) not in I(rise, spy=rise) and ("catching up", 1) in I([100.0] * 60, spy=rise[:-1] + [102]) and ("catching up", 1) not in I(rise[:-1] + [102], spy=rise[:-1] + [102])
wild = [100, 101] * 30; assert ("calm before a move", 1) in I(wild + [100.5] * 21 + [100.7]) and ("calm before a move", 1) not in I(wild + [100, 101] * 11 + [101.2]) and ("gap closing", -1) in I([102] * 20 + [101.7], prev=100) and ("gap closing", -1) not in I([102] * 20 + [102.3], prev=100)
assert ("late trend", 1) in I(rise, left=60) and ("late trend", 1) not in I(rise, left=200); assert set(K.SKILLS) == {v["id"] for v in K.versions()}
g0 = random.Random(3)
for _ in range(300):  # no skill may look ahead or break, whatever numbers the coach picks inside the limits
    c = [100.0]; [c.append(c[-1] * (1 + g0.gauss(0, .003))) for _ in range(g0.randint(1, 380))]; n = g0.choice(list(K.SKILLS)); p = {k: g0.uniform(l, h) for k, (_, l, h) in K.SKILLS[n][2].items()}; q = K.valid(n, p); assert q; assert K.SKILLS[n][0](c, dict(spy=c[:], prev=c[0] * .98, left=50, tone=1), q) in (-1, 0, 1)
assert K.valid("breakout", {"minutes": 45})["edge"] == .0005 and not any(K.valid(*a) for a in (("breakout", {"minutes": 999}), ("breakout", {"size": 5}), ("x", {}), ("breakout", {"minutes": "45"}), ("breakout", {"minutes": True})))
real_edge = d.edge; d.edge = lambda mem, k: "yes"  # the tests below are about everything else; the proof a kind of trade needs is tested at the end
s, m = d.fresh(), {}; assert d.step(s, m, mk(40, now, AAA=up), now, log=log); p = s["positions"]["AAA"]; assert len(s["ideas"]) == 3 and abs(p["size"] - 8) < 1e-9 and p["side"] == 1 and s["equity"] < 100
d.step(s, m, mk(40, now + 30, AAA=up), now + 30, log=log); assert len(s["ideas"]) == 3 and len(s["positions"]) == 1, "the same idea twice"
q = now + 60; e0 = s["balance"]; d.step(s, m, mk(40, q, AAA=flat + [102.0]), q, log=log); assert L[-1]["why"] == "target" and abs(L[-1]["pnl"] - 8 * (1.012 * .9995 / 1.0005 - 1)) < 1e-3 and abs(s["balance"] - e0 - L[-1]["pnl"]) < 1e-3 and s["followed"] == 3 and sum(b[0] for k in m.values() for b in k.values()) == 3
s, m = d.fresh(), {}; d.step(s, m, mk(40, now, BBB=flat + [99.8]), now, log=log); assert s["positions"]["BBB"]["side"] == -1; d.step(s, m, mk(40, now + 60, BBB=flat + [98.0]), now + 60, log=log); assert L[-1]["pnl"] > 0, "a short must win when the price falls"
s, m = d.fresh(), {}; assert not d.step(s, m, mk(40, now - 600, AAA=up), now) and not d.step(s, m, mk(40, END + 5, AAA=up), END + 5) and not s["positions"], "old prices or closed market"
d.step(s, m, mk(40, now, AAA=up), now, halt=True); assert s["ideas"] and not s["positions"], "the emergency stop must hold it"
s, m = d.fresh(), {}; d.step(s, m, mk(40, now, AAA=up), now, log=log); d.step(s, m, mk(40, END - 590, AAA=up), END - 590, log=log); assert not s["positions"] and not s["ideas"] and L[-1]["why"] in ("time is up", "market closes soon")
B = lambda r, n, b, j=0: {str(24 * i): [n, n * (r + (j if i % 2 else -j)), n] for i in range(b)}; V = lambda *a: d.verdict({"k": B(*a)}, "k"); v = lambda *a: V(*a)[0]
assert v(-.001, 3, 12) == "trying" and v(-.001, 5, 12) == "stopped" and v(-.001, 50, 3) == "trying" and v(.0001, 5, 70, .05) == "good" and V(.0001, 5, 70, .05)[3] == 2 and v(.002, 5, 12, .002) == "proven" and V(.002, 5, 12, .002)[3] == 5 and 2 <= V(.0009, 5, 70, .0035)[3] < 5 and V(.001, 5, 12, .0017)[3] <= 5
d.UNI = [f"S{i}" for i in range(60)]; s, m = d.fresh(), {}; W = {x: up for x in d.UNI}; d.step(s, m, mk(40, now, **W), now); assert s["leverage"] <= 2.02 and len(s["positions"]) == 25 and len(s["ideas"]) == 180, (s["leverage"], len(s["positions"]))
m = {f"breakout, with the market, {h} min": B(.002, 5, 70) for h in d.HOLDS}; s = d.fresh(); d.step(s, m, mk(40, now, **W), now); assert 4.8 < s["leverage"] <= 5.05, s["leverage"]
d.step(s, m, mk(40, now + 60, **{x: flat + [98.5] for x in d.UNI}), now + 60, log=log); assert s["equity"] < 94 and not s["stopped"] and not s.get("runs"); d.step(s, {}, mk(40, now + 700, **W), now + 700, log=log); assert s["positions"], "it must trade on after a big loss"
s, m, J = d.fresh(), {"old": {"1": [3, .1, 3]}}, []; lg = lambda **k: J.append(k["pnl"]); d.step(s, m, mk(40, now, AAA=up, **W), now, log=lg); s["balance"] -= 98.8; s["added"] = 98.8; n0 = len(s["positions"]); d.step(s, m, mk(40, now + 60, **{x: flat + [98.0] for x in d.UNI}), now + 60, log=lg)
r = s["runs"][0]; assert r["run"] == 1 and r["trades"] == n0 and r["left"] < 1 and r["worst"][0][1] < 0 and s["balance"] == 100 and "old" in m and len(m) > 1 and abs(100 + s["added"] - 98.8 * 2 + sum(J) - s["balance"]) < .01, (s["added"], sum(J))
s["balance"] = s["equity"] = 5.0; d.step(s, {}, mk(40, now + 1400, **W), now + 1400); assert s["positions"] and len(s["runs"]) == 1, "it must go on with five euro"
d.step = _st; g = random.Random(1); d.UNI = [f"S{i}" for i in range(30)]; s, m = d.fresh(), {}; C = {x: [100.0] for x in ["SPY"] + d.UNI}; J = []; most = 0
for i in range(385):
    for x in C: C[x].append(C[x][-1] * (1 + g.gauss(0, .001)))
    t = T + 60 * i + 60; d.step(s, m, {x: dict(t=[T + 60 * j for j in range(1, i + 2)], c=C[x][1:], start=T, end=END) for x in C}, t, log=lambda **k: J.append(k)); most = max(most, s.get("leverage", 0)); assert abs(s["balance"] - 100 - sum(j["pnl"] for j in J)) < .01
assert not s["positions"] and len(J) == s["trades"] > 100 and most <= 2.1 and len({k.split(',')[0] for k in m}) >= 8, sorted(m); print("a random day:", d.report(s)); d.write(d.F, s); assert d.read(d.F, None)["trades"] == s["trades"]
# crypto: own files, exchange limits per coin, margin call, own minutes
import coin, coach
d.use_crypto(); assert d.F.name == "coin_day.json" and d.skills.F.name == "brain_skills.json" and d.LEV_MAX == 40; d.UNI = ["BTC", "SOL", "TAO"]; lev = dict(BTC=40, SOL=20, TAO=5)
def ck(now, **x): return {k: dict(v, lev=lev[k]) for k, v in mk(40, now, **x).items() if k != "SPY"}
m = {f"breakout, {w} the market, {h} min": B(.002, 5, 70, .0005) for h in d.HOLDS for w in ("with", "against")}; assert d.verdict(m, "breakout, with the market, 5 min")[3] == 40
s = d.fresh(); d.step(s, m, ck(now, BTC=flat, SOL=up, TAO=up), now, V=four); assert abs(s["positions"]["SOL"]["size"] - 400) < 1 and s["positions"]["TAO"]["size"] <= 5 * 100 and sum(p["size"] / lev[x] for x, p in s["positions"].items()) <= 100.01, s["positions"]
s = d.fresh(); W = dict(BTC=up, SOL=up, TAO=up); d.step(s, m, ck(now, **W), now, V=four); assert 5 < s["leverage"] <= 40; s["positions"] = {"BTC": dict(s["positions"]["BTC"], size=3900.0)}; J = []; d.step(s, m, ck(now + 30, BTC=flat + [98.9], SOL=flat, TAO=flat), now + 30, log=lambda **k: J.append(k), V=four); assert s["equity"] > 0 and J[0]["pnl"] < -40 and not s.get("runs")
s = d.fresh(); s.update(positions={"BTC": dict(sym="BTC", side=1, entry=100.0, opened=now, hold=60, kind="k", size=3900.0, mark=100.0)}, day=d.day(now)); s["balance"] = 60.0; s["equity"] = s["day_start"] = 60.0; s["peak"] = 60.0; J = []; d.step(s, {}, ck(now + 30, BTC=flat + [99.7], SOL=flat, TAO=flat), now + 30, log=lambda **k: J.append(k), V=four); assert J[0]["why"] == "margin call" and s["margin_calls"] == 1
s = d.fresh(); s.update(positions={"BTC": dict(sym="BTC", side=1, entry=100.0, opened=now, hold=60, kind="k", size=3900.0, mark=100.0)}, day=d.day(now), since=1); J = []; d.step(s, {}, ck(now + 30, BTC=flat + [96.0], SOL=flat, TAO=flat), now + 30, log=lambda **k: J.append(k["pnl"]), V=four); assert len(s["runs"]) == 1 and s["runs"][0]["left"] < 0 and s["balance"] == 100 and s["equity"] > 99 and abs(100 + s["added"] + sum(J) - s["balance"]) < .01, "worse than broke must also restart at 100"
Q = []; coach.coach({}, [], 1, lambda q: Q.append(q) or "", [dict(r, who='crypto steady') for r in s["runs"]]); assert "The crypto steady trader lost all its money in 1 trades" in Q[0] and "k (-" in Q[0]
asked = []; coin.UNI = ["BTC"]; Z = T // 86400 * 86400; o = coin.merge({}, {"BTC": 5.0}, Z, Z + 600, lambda x, a: asked.append(a) or [(Z + 60 * i, 1.0 + i) for i in range(10)]); assert asked == [Z] and len(o["BTC"]["c"]) == 11 and o["BTC"]["c"][-1] == 5
o = coin.merge(o, {"BTC": 6.0}, Z, Z + 630, None); assert len(o["BTC"]["c"]) == 11 and o["BTC"]["c"][-1] == 6; o = coin.merge(o, {"BTC": 7.0}, Z, Z + 670, None); assert len(o["BTC"]["c"]) == 12; assert len(coin.merge(o, {"BTC": 7.0}, Z + 86400, Z + 86410, None)["BTC"]["c"]) == 1
# the coach
good = '[{"skill":"breakout","numbers":{"minutes":60,"edge":0.001},"why":"rarer <b>moves</b>"},{"skill":"breakout","numbers":{"minutes":9999}},{"skill":"rm -rf","numbers":{}},{"skill":["x"],"numbers":{}},{"skill":"snap back","numbers":{"leverage":40}},{"skill":"breakout","numbers":{"minutes":30,"edge":0.0005}}]'
A, notes = coach.coach({}, [], 1, lambda q: "Sure: " + good); assert [a["id"] for a in A] == ["breakout v2"] and "<" not in A[0]["why"]; assert len(coach.coach({}, A, 2, lambda q: good)[0]) == 1, "the same numbers twice"
for junk in ("", "no", "[1, 2]", "[{]", '{"skill": 1}'): assert coach.coach({}, A, 2, lambda q: junk)[0] == A
bad = {"breakout v2, with the market, 5 min": B(-.001, 15, 25), "breakout, with the market, 5 min": B(.001, 10, 25)}; assert coach.score(bad, "breakout v2")[0] == 375 and coach.score(bad, "breakout")[2] > 0; R, notes = coach.coach({'stocks': bad, 'crypto': {}}, A, 3, lambda q: ""); assert R[0]["retired"] == 3 and not coach.coach({'crypto': {k: dict(list(b.items())[:10]) for k, b in bad.items()}}, A, 3, lambda q: "")[0][0].get("retired")
d.write(d.skills.F, dict(versions=R)); assert len(K.versions()) == 10; d.write(d.skills.F, dict(versions=A)); assert len(K.versions()) == 11; d.write(d.skills.F, dict(versions=[dict(A[0], numbers={"minutes": 1})])); assert len(K.versions()) == 10; d.skills.F.write_text("{broken"); assert len(K.versions()) == 10
assert d.cost(5) == .00065; d.CRYPTO, d.COST = False, .0005; assert d.cost(2.5) == .004 and d.cost(200) == .0005 and d.result(dict(side=1, entry=2.5, cost=.004), 2.5) < -.0079; d.CRYPTO, d.COST = True, .00065
# a version that loses on stocks but wins on coins stays
good2 = {"breakout v2, with the market, 5 min": B(.001, 15, 25)}; assert not coach.coach({"stocks": bad, "crypto": good2}, A, 3, lambda q: "")[0][0].get("retired")
# the brain
import brain as b
kinds = [f"k{i}, with the market, 5 min" for i in range(20)]; W1 = {k: B(-.001 + i * .0002, 5, 12, .0004) for i, k in enumerate(kinds)}; W2 = {k: B(-.0013 + i * .0002, 5, 12, .0004) for i, k in enumerate(kinds)}; W3 = {k: B(-.0013 - i * .0002, 5, 12, .0004) for i, k in enumerate(kinds)}
assert b.trust(W1, W2)[0] > .99 and b.trust(W1, W3) == (0.0, 20) and b.trust(W1, {}) == (.25, 0) and b.trust({}, {}) == (.25, 0) and b.trust(W1, dict(list(W2.items())[:5]))[0] == .25
h = b.hints("stocks", W1, W2); n, e, w = h(kinds[0]); assert abs(n - 60) < 1 and abs(e - (-.13 + .03)) < .001 and w and not h(kinds[19])[2] and h("unknown") == (0, -.1, False); h = b.hints("crypto", W3, W1); assert h(kinds[0])[0] == 0 and not h(kinds[0])[2], "no trust, no influence"
z = b.summary(1, dict(stocks=W1, crypto=W2)); assert z["results"] == dict(stocks=1200, crypto=1200) and len(z["both"]) == 20 and z["exits"][0]["name"] == "5 min" and z["exits"][0]["n"] == 2400
# the team, on stocks again
d.step = lambda *a, **k: _st(*a, **{"V": four, **k}); d.TEAM, d.STYLES = TEAM, STYLES; d.COST, d.UNI, d.REF, d.LEV_MAX, d.CRYPTO = .0005, ["AAA", "BBB"], "SPY", 5.0, False; J = []; lg = lambda **k: J.append(k)
s, m = d.fresh(), {}; d.step(s, m, mk(40, now, AAA=up), now, log=lg); Q = s["team"]; assert len(s["ideas"]) == 7 and set(Q) == set(TEAM) - {"steady"} and all(("AAA" in a["positions"]) == (w not in ("reverser", "picky")) for w, a in [("steady", s), *Q.items()]); assert "tight" in Q["quick"]["positions"]["AAA"]["kind"] and "wide" in Q["runner"]["positions"]["AAA"]["kind"] and s["positions"]["AAA"]["kind"].endswith(" min")
d.step(s, m, mk(40, now + 60, AAA=flat + [100.9]), now + 60, log=lg); assert "quick" in [j["who"] for j in J if j["why"] == "target"] and "steady" not in [j["who"] for j in J] and "AAA" in Q["runner"]["positions"] and "AAA" in s["positions"] and s["followed"] == 2
d.step(s, m, mk(40, now + 90, AAA=flat + [99.4]), now + 90, log=lg); assert "AAA" not in s["positions"] and "AAA" in Q["runner"]["positions"]
for w, a in [("steady", s), *Q.items()]: assert abs(100 + a.get("added", 0) + sum(j["pnl"] for j in J if j["who"] == w) - a["balance"]) < .01, w
s, m = d.fresh(), {}; d.step(s, m, mk(40, now, AAA=up), now, hint=lambda k: (60, -.2, True)); assert not s["positions"] and s["team"]["explorer"]["positions"] and len(s["ideas"]) == 7, "warned by the other market: only the explorer tries it"
s = d.fresh(); d.step(s, {}, mk(40, now, AAA=up), now, hint=lambda k: (60, .3 if "20 min" in k else -.1, False)); assert s["positions"]["AAA"]["hold"] == 20 and s["leverage"] <= 2, "the other market's favourite first, without extra leverage"
s, m = d.fresh(), {"breakout, with the market, 5 min": B(.001, 2, 3)}; d.step(s, m, mk(40, now, AAA=up), now); assert s["team"]["explorer"]["positions"]["AAA"]["kind"] != "breakout, with the market, 5 min"
s = d.fresh(); d.step(s, {}, mk(40, END - 1500, AAA=up), END - 1500); assert {o["hold"] for o in s["ideas"].values()} == {5, 20}, "no long trades just before the close"
s = d.fresh(); d.step(s, {}, mk(40, now, AAA=up), now); s["team"]["runner"].update(balance=.2, positions={}); d.step(s, {}, mk(40, now + 60, AAA=up), now + 60); assert len(s["team"]["runner"]["runs"]) == 1 and not s.get("runs"), "one broke trader must not restart the others"
# the race
R0, DAY = d.RACE0, 86400; assert d.race(R0 - 9)[2] == 100 and abs(d.race(R0 + 7 * DAY)[2] - 316.23) < .01 and d.race(R0 + 14 * DAY)[0] == 2 and d.race(R0 + 14 * DAY)[2] == 100
gk = {f"breakout, with the market, {h} min": B(.0005, 5, 30, .004) for h in (5, 20, 60)}; assert d.verdict(gk, "breakout, with the market, 5 min")[0] == "good"; sh = (R0 // DAY + 3) * DAY + 60000
def at(t, c): return {k: dict(t=[t - 60 * (len(v) - 1 - i) for i in range(len(v))], c=v, start=t - 9000, end=t + 9000) for k, v in dict(SPY=[100 + i * .01 for i in range(40)], AAA=c).items()}
def size(eq, mem): s = d.fresh(); s["balance"] = s["equity"] = eq; d.step(s, mem, at(sh, up), sh); return s["positions"]["AAA"]["size"] / eq, s["behind"], s["team"]["explorer"]["positions"]["AAA"]["size"]
d.LEV_MAX = 40.0; a0, a1 = size(1000.0, gk), size(100.0, gk); assert not a0[1] and a1[1] and abs(a0[0] - .2) < .01 and abs(a1[0] - .2) < .01 and a1[2] <= 8.01, (a0, a1)  # behind, but not proven: no extra
pk = {k: B(.002, 5, 30, .004) for k in gk}; b0, b1 = size(1000.0, pk), size(100.0, pk); assert d.verdict(pk, "breakout, with the market, 5 min")[0] == "proven" and b1[0] > b0[0] * 1.5, (b0, b1)
assert abs(size(100.0, {})[0] - .08) < .001, "being behind must not raise bets on unproven trades"; d.LEV_MAX = 5.0
s = d.fresh(); J = []; d.step(s, gk, at(sh, up), sh, log=lambda **k: J.append(k)); s["balance"] = 250.0; e2 = sh + 14 * DAY; d.step(s, gk, at(e2, flat), e2, log=lambda **k: J.append(k)); assert s["race"] == 2 and s["races"][0]["left"] > 240 and not s.get("runs") and s["balance"] == 100 and s["added"] < -140 and s["team"]["runner"]["race"] == 2
# plans and evolution
c = lambda kind, state="trying", e=.1, n=50, warned=False, style="": ((state, 0, 0, 2), e, n, warned, dict(kind=kind), style, "yes"); wm, am = "breakout, with the market, 5 min", "snap back v3, against the market, 5 min"
assert d.allowed(TEAM["follower"], c(wm)) and not d.allowed(TEAM["follower"], c(am)) and d.allowed(TEAM["reverser"], c(am)) and not d.allowed(TEAM["reverser"], c(wm)) and d.allowed(TEAM["picky"], c(wm)) and not d.allowed(TEAM["picky"], c(wm, n=10)) and not d.allowed(TEAM["picky"], c(wm, e=-.1))
assert not any(d.allowed(p, c(wm, "stopped")) for p in TEAM.values()) and [w for w in TEAM if d.allowed(TEAM[w], c(wm, warned=True))] == ["explorer"]
g = random.Random(5)
for _ in range(400): p = d.change(g.choice(list(TEAM.values())), g); assert "explore" not in p and .05 <= p.get("size", .08) <= .2 and 1 <= p.get("lev", 2) <= 4 and d.about(p)
s, m = d.fresh(), {}; J = []; lg = lambda **k: J.append(k); d.step(s, m, at(sh, up), sh, log=lg); Q = s["team"]; b = s["team"]["bold"]["positions"]["AAA"]; assert abs(b["size"] - 20) < .1 and b["size"] > s["positions"]["AAA"]["size"] * 2
kc = lambda w: d.closer(Q[w], w, at(sh, up), {}, sh, lg)
assert d.evolve(s, sh, kc, g) is None, "nobody has 40 trades yet"
for w, a in [("steady", s), *Q.items()]: a.update(plan_n=50, plan_sum=dict(runner=2.0, bold=-9.0, quick=-30.0, explorer=50.0).get(w, -4.0))
Q["bold"]["balance"] = 80.0; o = d.evolve(s, sh, kc, g); assert (o["who"], o["learned_from"]) == ("bold", "runner") and Q["bold"]["balance"] == 100 and not Q["bold"]["positions"] and Q["bold"]["generation"] == 2 and Q["bold"]["plan"] != TEAM["runner"] and Q["quick"]["plan"] == TEAM["quick"] and not Q["bold"].get("runs") and len(s["evolution"]) == 1
assert d.evolve(s, sh, kc, g)["who"] != "bold", "a new plan first gets its 40 trades"
for w, a in [("steady", s), *Q.items()]: assert abs(100 + a.get("added", 0) + sum(j["pnl"] for j in J if j["who"] == w) - a["balance"]) < .01 or w == "bold", w
assert TEAM["bold"] == dict(size=.2, lev=4.0), "the starting plans must stay as they are"
for a in Q.values(): a.update(plan_n=50, plan_sum=-5.0)
Q["picky"]["plan_sum"] = -60.0; n0 = len(s["evolution"]); d.step(s, m, at(sh + 60, up), sh + 60); assert len(s["evolution"]) == n0; d.step(s, m, at(sh + DAY, up), sh + DAY); assert len(s["evolution"]) == n0 + 1 and s["evolution"][0]["who"] == "picky"
# more coins than questions allowed at once
coin.UNI = [f"C{i}" for i in range(40)]; ms = {x: 1.0 for x in coin.UNI}; N = []; o = coin.merge({}, ms, Z, Z + 6000, lambda x, a: N.append(x) or [(Z + 60 * i, 1.0) for i in range(100)]); assert 22 <= len(N) <= 26 and len(o) == len(N); o2 = coin.merge(o, ms, Z, Z + 6030, lambda x, a: N.append(x) or [(Z + 60 * i, 1.0) for i in range(100)]); assert len(o2) == 40
def boom(x, a): raise OSError("429")
kp = {}; o3 = coin.merge({"C1": dict(t=[Z], c=[2.0])}, ms, Z, Z + 6000, boom, kp); assert o3 == {} and list(kp) == ["C1"]; d.CRYPTO = True; assert d.cost(5, .001) == .001; d.CRYPTO = False; assert d.cost(5, .001) == .002
# proof before money
d.edge = real_edge; E = lambda r, n, b: d.edge({"k": B(r, n, b)}, "k")
one = {str(96 * 5 + i): [10, .1, 10] for i in range(40)}; assert d.edge({"k": one}, "k") == "maybe" and d.verdict({"k": one}, "k")[0] == "good" and d.verdict({"k": one}, "k")[3] == d.LEV, "one great day, however many results, is one event: only small tests, no extra leverage"
two = {**one, "0": [5, -.001, 0], "96": [5, -.001, 0]}; assert not d.lasting({"k": two}, "k") and d.lasting({"k": {**two, "0": [5, .001, 5]}}, "k"), "most days must be good"
assert d.edge({}, "k") == "no" and E(.002, 5, 10) == "yes" and E(.002, 5, 3) == "maybe" and E(.002, 2, 3) == "no" and E(-.001, 10, 10) == "no" and E(.0002, 20, 10) == "maybe" and E(.01, 50, 2) == "no"
d.COST, d.UNI, d.REF, d.LEV_MAX, d.CRYPTO, d.TEAM, d.STYLES = .0005, ["AAA"], "SPY", 5.0, False, TEAM, STYLES; kk = "breakout, with the market, 20 min"
s, m = d.fresh(), {}; d.step(s, m, at(sh, up), sh); assert len(s["ideas"]) == 7 and [w for w, a in [("steady", s), *s["team"].items()] if a["positions"]] == ["explorer"], "unknown kinds are followed, only the explorer pays"
s = d.fresh(); d.step(s, {kk: B(.003, 5, 3)}, at(sh, up), sh); assert abs(s["positions"]["AAA"]["size"] - 2) < .01 and s["positions"]["AAA"]["kind"] == kk, "a promising kind gets a small test trade"
s = d.fresh(); d.step(s, {kk: B(.003, 5, 12)}, at(sh, up), sh); assert s["positions"]["AAA"]["size"] > 7.9 and s["team"]["explorer"]["positions"]["AAA"]["size"] < 2.01, "a kind that earned it gets real size"
s = d.fresh(); d.step(s, {}, at(sh, [1.0] * 40 + [1.01]), sh); assert not s["ideas"] and not s["team"]["explorer"]["positions"], "a 1 dollar share costs more than it can win"
# a file another program is reading must not lose a round
real, tries = os.replace, []
def busy(a, b):
    tries.append(1)
    if len(tries) < 4: raise PermissionError("in use")
    return real(a, b)
os.replace = busy; f = d.H / "busy.json"; d.write(f, [7]); assert d.read(f, 0) == [7] and len(tries) == 4
def never(a, b): raise PermissionError("in use")
os.replace = never; sleep, d.time.sleep = d.time.sleep, lambda x: None
try: d.write(f, [8]); raise SystemExit("a save that failed must be reported")
except PermissionError: pass
os.replace, d.time.sleep = real, sleep; assert d.read(f, 0) == [7]
# when the account cannot be saved, the journal may not know about the round either
d.step = _st; d.UNI = ["AAA"]; s = d.fresh(); d.step(s, {}, at(sh, up), sh); d.write(d.F, s); d.JR.write_text("", encoding="utf-8"); clock, d.time.time = d.time.time, lambda: sh + 60; pp, d.prices = d.prices, lambda: at(sh + 60, flat + [98.0]); ww = d.write
def full(p, x):
    if p == d.F: raise PermissionError("in use")
    ww(p, x)
d.write = full
try: d.tick(); raise SystemExit("must fail")
except PermissionError: pass
assert d.JR.read_text(encoding="utf-8") == ""; d.write = ww; d.tick(); J = [d.json.loads(l) for l in d.JR.read_text(encoding="utf-8").splitlines()]; assert len(J) == 1 and J[0]["who"] == "explorer" and abs(d.read(d.F, 0)["team"]["explorer"]["balance"] - 100 - J[0]["pnl"]) < .001; d.time.time, d.prices = clock, pp
print("ALL TESTS PASSED")
