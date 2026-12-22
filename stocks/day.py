"""The day trader: many short paper trades with leverage, buying and shorting, to learn fast. Paper only, pretend money, no orders to anyone.
Twice a minute it reads fresh prices of 140 US stocks and uses its skills (skills.py) to look for ideas. Every idea is followed seven times, with different exits, whether the account takes it or not, and every result teaches it. It starts knowing nothing and uses no price history from before today's session.
Eight traders use one memory. Four fixed ones: steady (5 to 60 minutes), quick (tight stop, 5 or 20 minutes), runner (wide stop, 1 to 3 hours) and explorer (takes the kinds of trades it knows least). Four more start as follower, reverser, picky and bold, and evolve: every four hours the weakest gets a changed copy of the best plan. brain.py adds what the other market has learned. Each picks its own leverage: 2x while it is trying, and for kinds of trades whose results are clearly above zero as much as their results justify (half of what the Kelly rule says, counted from the cautious end of the average), up to the market's maximum: 5x on stocks (the EU limit for private CFD traders), on crypto what the exchange allows per coin, 3x to 40x. It has no loss limit (the owner's wish, for testing): under 1 euro it is broke and starts a new run with 100 euro, and it keeps everything it has learned. Every trader races from 100 to 1000 euro in 14 days; who is behind the plan bets more on kinds of trades that are clearly above zero, never on others. Only the explorer pays to try unknown kinds; the others wait until the followed ideas show a profit after costs (edge below). If half of the margin is gone everything is closed, as at a real broker. All is closed 10 minutes before the session ends (stocks: market close, crypto: midnight UTC).
  day.py            rounds 30 seconds apart for about a minute and a half (started by Hermes every one to two minutes)
  day.py --report   the account in words
  --crypto          the same trader on 40 coins, day and night, with its own account and its own memory"""
import json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import random
import brain, data, news, skills
H = data.HOME; F, MEM, JR, LOCK = H / "day.json", H / "day_learned.json", H / "day_journal.jsonl", H / ".day.lock"; STOPS = [H / "STOP"]
COST = .0005  # each way: half the spread and slippage, taken on the full leveraged amount
FRESH, PAUSE = 180, 600; STYLES = {"": (.006, .012, (5, 20, 60)), " tight stop": (.003, .006, (5, 20)), " wide stop": (.012, .036, (60, 180))}  # stop, target, minutes
# The first four never change: they are the yardstick. The other four evolve. What a plan can say: way of closing, kind of skills, with or against the market, size, leverage before proof, how much evidence it wants.
TEAM = {"steady": dict(style=""), "quick": dict(style=" tight stop"), "runner": dict(style=" wide stop"), "explorer": dict(explore=True), "follower": dict(skills="follow", side="with"), "reverser": dict(skills="reverse"), "picky": dict(proof=30), "bold": dict(size=.2, lev=4.0)}
FIXED = ("steady", "quick", "runner", "explorer"); REVERSE = ("snap back", "gap closing", "catching up"); PLAN_TRADES = 40
START, GOAL = 100.0, 1000.0
COSTLY = .3  # an idea whose costs, in and out, are more than this part of its target is left alone: it can hardly win. A share of 1 dollar costs 2% per trade, more than the whole target.
EDGE_N, EDGE_BLOCKS, EDGE = 30, 4, .0005; DAYS, GOOD_DAYS = 3, .6; TEST_N, TEST_BLOCKS, TEST_SIZE = 15, 3, .02  # real size needs 30 results in 4 quarters of an hour and 0.05% left after costs; a positive start gets a small test trade. Since 22 December 2026 also 3 separate days, 60% of them good: one rally fills many quarters of an hour but is one event. Replayed over 28 days of coin prices the rule without days turned 100 into 54, with days into 88: it loses less, it does not earn
SIZE, LEV, LEV_MAX, BROKE = .08, 2.0, 5.0, 1.0; ENOUGH, BLOCKS, KEEP = 40, 10, 700
MORE = "PLTR UBER SHOP COIN HOOD MU MRVL SMCI ARM SNOW CRWD PANW NET DDOG ABNB DASH RBLX SPOT MELI SE BABA PDD TSM ASML DELL ANET NOW INTU ADSK LRCX KLAC AMAT ON MSTR CCL DAL UAL MAR BKNG CMG LULU PINS AFRM RKLB VRT GEV CEG VST FCX NEM".split()  # lively and liquid; no company news is read for these
UNI, REF, CRYPTO = data.OLD + data.NEW + MORE, "SPY", False
def use_crypto():
    global F, MEM, JR, LOCK, COST, UNI, REF, LEV_MAX, CRYPTO, prices
    import coin; F, MEM, JR, LOCK = H / "coin_day.json", H / "coin_learned.json", H / "coin_journal.jsonl", H / ".coin.lock"; COST, UNI, REF, LEV_MAX, CRYPTO, prices = .00065, coin.UNI, "BTC", 40.0, True, coin.prices
day = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
def read(p, d):
    try: return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError: return d
def write(p, x): t = p.with_suffix(".tmp"); t.write_text(json.dumps(x), encoding="utf-8"); data.swap(t, p)
def fresh(): return dict(since=None, balance=START, equity=START, peak=START, day=None, day_start=START, stopped=None, positions={}, ideas={}, last={}, trades=0, won=0, today=0, followed=0, curve=[], ts=0)
def prices():
    """symbol -> {t: [times], c: [closes], start, end}. Minute prices of today, eight questions for 141 symbols."""
    S = ["SPY"] + UNI
    def f(i): return json.loads(data.get("https://query1.finance.yahoo.com/v8/finance/spark?symbols=" + ",".join(S[i:i + 20]) + "&range=1d&interval=1m", 15, 2))
    out = {}
    with ThreadPoolExecutor(5) as p:
        for j in p.map(f, range(0, len(S), 20)):
            for k, v in j.items():
                P = [(t, c) for t, c in zip(v.get("timestamp") or [], v.get("close") or []) if c and c > 0]
                if P: out[k] = dict(t=[x[0] for x in P], c=[x[1] for x in P], start=v["start"], end=v["end"], prev=v.get("previousClose"))
    return out
def verdict(mem, k):
    """(state, average % per trade, results, leverage it may use). Results of the same quarter of an hour count as one observation: prices move together."""
    B = list(mem.get(k, {}).values()); n = sum(b[0] for b in B)
    if not n: return "trying", 0.0, 0, LEV
    avg = sum(b[1] for b in B) / n; A = [b[1] / b[0] for b in B]; m = sum(A) / len(A); var = sum((x - m) ** 2 for x in A) / max(1, len(A) - 1); low = m - 2 * (var / len(A)) ** .5; lev = LEV
    if n < ENOUGH or len(B) < BLOCKS: s = "trying"
    elif avg <= 0 or m <= 0: s = "stopped"
    elif low <= 0 or not lasting(mem, k): s = "good"
    else: s, lev = "proven", max(LEV, min(LEV_MAX, .5 * low / max(var, 1e-7)))
    return s, 100 * avg, n, lev
def lasting(mem, k):
    """Did it work on at least three separate days, and on most of them?"""
    D = {}
    for b, v in mem.get(k, {}).items(): d = D.setdefault(int(b) // 96, [0, 0.0]); d[0] += v[0]; d[1] += v[1]
    return len(D) >= DAYS and sum(v[1] > 0 for v in D.values()) >= GOOD_DAYS * len(D)
def edge(mem, k):
    """"yes": this kind of trade has earned real size. "maybe": a positive start, small test trades. "no": unknown or losing; every idea is followed anyway, so learning costs nothing."""
    B = list(mem.get(k, {}).values()); n = sum(b[0] for b in B); low = sum(b[1] for b in B) / (n + ENOUGH); return "yes" if n >= EDGE_N and len(B) >= EDGE_BLOCKS and low > EDGE and lasting(mem, k) else "maybe" if n >= TEST_N and len(B) >= TEST_BLOCKS and low > 0 else "no"
def leave(p, px, now, end):
    g = p["side"] * (px / p["entry"] - 1); return "stop" if g <= -p.get("stop", .006) else "target" if g >= p.get("target", .012) else "time is up" if now - p["opened"] >= p["hold"] * 60 else "market closes soon" if now >= end - 600 else None
def cost(px, own=None): return own or COST if CRYPTO else max(COST, .01 / px)  # a cheap stock costs at least a cent each way
def result(p, px): c = p.get("cost", COST); return p["side"] * (px * (1 - p["side"] * c) / (p["entry"] * (1 + p["side"] * c)) - 1)
def filled(p, px, w): return p["entry"] * (1 + p["side"] * p.get("target", .012)) if w == "target" else px  # never better than the target, even when the price jumps past it
def restart(s, now, close, why="broke", into="runs"):
    """Broke: close what is left, write down what the run cost and why, begin again with fresh pretend money. The memory stays."""
    for x in list(s["positions"]): close(x, why)
    K = sorted(s.get("run_kinds", {}).items(), key=lambda k: k[1]); n = len(s.setdefault(into, [])) + 1
    s[into].append(dict(run=n, start=s.get("run_start") or s["since"], end=int(now), trades=s["trades"] - s.get("run_trades0", 0), top=round(s["peak"], 2), left=round(s["balance"], 4), worst=[[k, round(v, 2)] for k, v in K[:3] if v < 0]))
    s["added"] = s.get("added", 0) + START - s["balance"]; s.update(balance=START, equity=START, peak=START, day_start=START, run_kinds={}, run_start=int(now), run_trades0=s["trades"])
def clock():
    """The start and length of the race, the same for both markets. new_challenge.py writes it."""
    try: r = json.loads((Path(__file__).resolve().parent.parent / "race.json").read_text(encoding="utf-8")); return int(r["start"]), int(r["days"])
    except (OSError, ValueError, KeyError): return 1797958800, 14
RACE0, RACE_DAYS = clock(); EVOLVE_H = 4  # the race: 100 to 1000 euro in 14 days, then everybody starts again and keeps the memory
def race(now):
    """(number of the race, days gone, what a trader should have by now)"""
    n = max(0, int((now - RACE0) // (RACE_DAYS * 86400))); d = max(0.0, (now - RACE0) / 86400 - n * RACE_DAYS); return n + 1, d, START * (GOAL / START) ** (d / RACE_DAYS)
def account(): return {k: v for k, v in fresh().items() if k not in ("ideas", "last", "followed")}
def allowed(plan, c):
    """Does this way of trading an idea fit the plan? c = (verdict, expected %, evidence, warned, order, style, edge)"""
    (state, _, _, _), e, n, warned, o, style, has = c; name, side, _ = o["kind"].rsplit(", ", 2); back = name.startswith(REVERSE)
    if state == "stopped" or plan.get("explore"): return state != "stopped"
    if has == "no": return False
    return not (state == "trying" and warned) and plan.get("style") in (None, style) and (not plan.get("side") or side.startswith(plan["side"])) and (not plan.get("skills") or back == (plan["skills"] == "reverse")) and (not plan.get("proof") or n >= plan["proof"] and e > 0)
def about(plan):
    if plan.get("explore"): return "tries what the brain knows least"
    W = {None: "any way of closing", "": "5 to 60 minutes, normal stop", " tight stop": "5 or 20 minutes, tight stop", " wide stop": "1 to 3 hours, wide stop"}; T = [W[plan.get("style")]]
    if plan.get("skills"): T.append("follows moves" if plan["skills"] == "follow" else "bets on reversals")
    if plan.get("side"): T.append(f"only {plan['side']} the market")
    if plan.get("proof"): T.append(f"only trades with {plan['proof']} good results")
    if plan.get("size", SIZE) != SIZE or plan.get("lev", LEV) != LEV: T.append(f"{100 * plan.get('size', SIZE):.0f}% per trade, up to {plan.get('lev', LEV):.1f}x before proof")
    return ", ".join(T)
def change(plan, g):
    """A copy with one or two things changed."""
    p = {k: v for k, v in plan.items() if k != "explore"}; O = dict(style=[None, "", " tight stop", " wide stop"], skills=[None, "follow", "reverse"], side=[None, "with", "against"], proof=[0, 15, 30, 60], size=[.05, .08, .12, .2], lev=[1.0, 2.0, 3.0, 4.0])
    for k in g.sample(sorted(O), g.choice((1, 1, 2))): p[k] = g.choice([v for v in O[k] if v != p.get(k, {"size": SIZE, "lev": LEV, "proof": 0}.get(k))])
    return p
def average(a): return a["plan_sum"] / a["plan_n"] if a.get("plan_n") else 0.0
def evolve(s, now, close_for, g):
    """Every four hours: of the four that evolve, the one with the worst average per trade gets a changed copy of the best plan of the team. Both need 40 trades with their plan. What everybody learned stays in the shared memory."""
    T = s["team"]; A = {"steady": s, **T}; ready = {w: a for w, a in A.items() if a.get("plan_n", 0) >= PLAN_TRADES and w in TEAM}; can = [w for w in ready if w not in FIXED]
    if not can: return None
    worst = min(can, key=lambda w: average(ready[w])); D = [w for w in ready if w not in (worst, "explorer")]
    if not D or average(ready[best := max(D, key=lambda w: average(ready[w]))]) <= average(ready[worst]): return None
    a = T[worst]; old = about(a["plan"]); p = change(ready[best]["plan"], g)
    for _ in range(20):
        if all(p != x["plan"] for x in A.values()): break
        p = change(ready[best]["plan"], g)
    note = dict(t=int(now), who=worst, learned_from=best, old=old, new=about(p), old_avg=round(average(a), 3), best_avg=round(average(ready[best]), 3)); restart(a, now, close_for(worst), "a better plan", "plans"); a.update(plan=p, plan_n=0, plan_sum=0.0, generation=a.get("generation", 1) + 1); s["evolution"] = ([note] + s.get("evolution", []))[:40]; return note
def closer(a, who, P, px, now, log):
    def close(x, w):
        p = a["positions"].pop(x); r = result(p, filled(p, px.get(x, p["mark"]), w)); g = p["size"] * r; a["balance"] += g; a["trades"] += 1; a["today"] += 1; a["won"] += g > 0; R = a.setdefault("run_kinds", {}); R[p["kind"]] = R.get(p["kind"], 0) + g; a["plan_n"] = a.get("plan_n", 0) + 1; a["plan_sum"] = round(a.get("plan_sum", 0.0) + 100 * r, 4); log(t=int(now), who=who, sym=x, side=p["side"], kind=p["kind"], size=round(p["size"], 2), pnl=round(g, 4), pct=round(100 * r, 3), minutes=round((now - p["opened"]) / 60, 1), why=w)
    return close
def trade(a, who, new, P, px, now, end, log, halt):
    """One round of one trader's account: exits, value, margin, broke, then its pick of the new ideas. new: per idea a list of (kind's verdict, expected %, evidence, warned, order)."""
    close = closer(a, who, P, px, now, log)
    def value():
        for x, p in a["positions"].items(): p["mark"] = px.get(x, p["mark"])
        a["equity"] = a["balance"] + sum(p["size"] * result(p, p["mark"]) for p in a["positions"].values()); a["peak"] = max(a["peak"], a["equity"])
    for x in list(a["positions"]):
        if x in px and (w := leave(a["positions"][x], px[x], now, end)): close(x, w)
        elif x not in px and now >= end - 120: close(x, "market closes, last known price")
    value(); top = lambda x: min(LEV_MAX, (P.get(x) or {}).get("lev") or a["positions"].get(x, {}).get("lev") or LEV_MAX); margin = lambda: sum(p["size"] / top(x) for x, p in a["positions"].items())
    if a["positions"] and a["equity"] < .5 * margin(): a["margin_calls"] = a.get("margin_calls", 0) + 1; [close(x, "margin call") for x in list(a["positions"])]; value()
    if a["equity"] < BROKE: restart(a, now, close); value()
    n, _, pace = race(now)
    if a.setdefault("race", n) != n: restart(a, now, close, "the 14 days are over", "races"); a["race"] = n; value()
    a["behind"] = a["equity"] < .98 * pace
    plan = a["plan"]; a["about"] = about(plan) + ("" if plan.get("explore") else ", waits for proof"); want, explore = [], bool(plan.get("explore")); size0, lev0 = plan.get("size", SIZE), plan.get("lev", LEV)
    for choices in new:
        C = [c for c in choices if allowed(plan, c)]
        if C and explore: c = min(C, key=lambda c: c[2]); want.append((c[2], c))
        elif C: key = lambda c: (c[0][0] == "proven", c[1], -c[2]); c = max(C, key=key); want.append((key(c), c))
    gross = sum(p["size"] for p in a["positions"].values())
    for _, c in sorted(want, key=lambda b: b[0], reverse=not explore) if not halt else []:
        (state, _, _, lev), o = c[0], c[4]; test = explore or c[6] == "maybe"  # the explorer only tries: every idea is followed anyway, so bigger tries teach nothing extra
        if explore: state, lev = "trying", LEV
        elif state == "trying": lev = min(lev0, LEV_MAX)
        elif a["behind"] and state == "proven": lev = min(LEV_MAX, 2 * lev)  # behind the plan: dare more, but only where the results are clearly above zero
        size = min((size0 if state == "trying" else max(size0, lev / 10)) * a["equity"], lev * a["equity"] - gross, (a["equity"] - margin()) * top(o["sym"]))
        if test: size = min(size, TEST_SIZE * a["equity"])
        if o["sym"] in a["positions"] or size < .02: continue
        a["positions"][o["sym"]] = dict(o, size=size, mark=o["entry"], state=state, lev=top(o["sym"])); gross += size
    value(); a["leverage"] = round(sum(p["size"] for p in a["positions"].values()) / max(a["equity"], .01), 2)
    if not a["curve"] or now - a["curve"][-1][0] >= 55: a["curve"] = (a["curve"] + [[int(now), round(a["equity"], 3)]])[-(5000 if who == "steady" else 1500):]
def step(s, mem, P, now, tone=lambda x: 0, log=lambda **k: None, halt=False, V=None, hint=lambda k: (0, 0.0, False)):
    """One round for the whole team. First every followed idea that is finished goes into the memory, then new ideas are followed, then each trader acts. s is the steady trader's account and holds the shared ideas; the others are in s["team"]."""
    ref = P.get(REF)
    if not ref or not ref["start"] <= now < ref["end"] or now - ref["t"][-1] > FRESH: return False
    end = ref["end"]; px = {x: v["c"][-1] for x, v in P.items() if now - v["t"][-1] <= FRESH}; T = s.setdefault("team", {}); [T.setdefault(w, account()) for w in TEAM if w != "steady"]; [a.setdefault("plan", dict(TEAM[w])) for w, a in [("steady", s), *T.items()] if w in TEAM]; team = [("steady", s)] + [(w, T[w]) for w in TEAM if w != "steady"]
    s["race0"], s["race_days"] = RACE0, RACE_DAYS; better = now - s.setdefault("evolved", int(now)) >= EVOLVE_H * 3600
    if s["day"] != day(now): s["last"] = {}; s["ideas"] = {k: v for k, v in s["ideas"].items() if day(v["opened"]) == day(now)}
    for _, a in team:
        if a["day"] != day(now): a.update(day=day(now), day_start=a["equity"], today=0)
        a["since"] = a["since"] or int(now); a["stopped"] = None
    for k in list(s["ideas"]):
        p = s["ideas"][k]; x = p["sym"]
        if x not in px or not (w := leave(p, px[x], now, end)): continue
        r = result(p, filled(p, px[x], w)); b = mem.setdefault(p["kind"], {}).setdefault(str(int(p["opened"] // 900)), [0, 0.0, 0]); b[0] += 1; b[1] = round(b[1] + r, 6); b[2] += r > 0; s["followed"] += 1; del s["ideas"][k]
        while len(mem[p["kind"]]) > KEEP: del mem[p["kind"]][min(mem[p["kind"]], key=int)]
    new, seen = [], {}
    if now < end - 600:
        m = ref["c"]; market = m[-1] / m[-min(31, len(m))] - 1
        for x in UNI:
            if x not in px: continue
            for name, d in skills.look(P[x]["c"], dict(tone=tone(x), spy=m, prev=P[x].get("prev"), left=(end - now) / 60), V):
                if now - s["last"].get(f"{name}|{x}", 0) < (3600 if name.startswith("news") else PAUSE): continue
                s["last"][f"{name}|{x}"] = int(now); L = []; new.append(L)
                for style, (stop, target, holds) in STYLES.items():
                    if 2 * cost(px[x], P[x].get("cost")) > COSTLY * target: continue
                    for h in holds:
                        if h * 30 > end - 600 - now: continue  # less than half of its time is left today
                        k = f"{name}, {'with' if d * market > 0 else 'against'} the market, {h} min{style}"; o = dict(sym=x, side=d, entry=px[x], opened=int(now), hold=h, kind=k, stop=stop, target=target, cost=cost(px[x], P[x].get("cost"))); s["ideas"][f"{name}|{x}|{h}{style}|{int(now)}"] = o
                        if k not in seen: v = verdict(mem, k); n, e, warned = hint(k); seen[k] = v, (v[1] * v[2] + e * n) / (v[2] + n + ENOUGH), v[2] + n, warned, edge(mem, k)
                        L.append((*seen[k][:4], o, style, seen[k][4]))
    if better: s["evolved"] = int(now); evolve(s, now, lambda w: closer(T[w], w, P, px, now, log), random)
    for w, a in team: trade(a, w, new, P, px, now, end, log, halt)
    s["ts"] = int(now); s["market_open"] = True; return True
def table(mem): return sorted([dict(kind=k, state=v[0], avg_pct=round(v[1], 3), n=v[2], lev=round(v[3], 1), won=sum(b[2] for b in mem[k].values())) for k in mem for v in [verdict(mem, k)]], key=lambda r: -r["avg_pct"])
def tick():
    s, mem, N = read(F, None) or fresh(), read(MEM, {}), None if CRYPTO else news.read()
    lines = []
    def log(**r):
        D = s.setdefault("days", {}).setdefault(day(r["t"]), [0, 0.0, 0]); D[0] += 1; D[1] = round(D[1] + r["pct"], 4); D[2] += r["pnl"] > 0  # the learning curve: trades, sum of %, won
        lines.append(json.dumps(r) + "\n")
    def tone(x): t = None if CRYPTO else news.tone(x, N=N); return t["tone"] if t else 0
    now = time.time(); P = prices(); now = time.time(); market = "crypto" if CRYPTO else "stocks"; ok = step(s, mem, P, now, tone, log, any(p.exists() for p in STOPS), skills.versions(), brain.hints(market, mem, brain.read(brain.MEM[brain.other(market)], {})))
    if not ok: s["market_open"] = False; s["ts"] = int(now)
    s["kinds"] = table(mem); s["skills"] = [dict(v, text=skills.SKILLS[v["skill"]][1]) for v in skills.versions()]; write(F, s)  # the account first: when this fails nothing has been written and the next round starts from the same point
    if ok: write(MEM, mem)
    if lines:
        with open(JR, "a", encoding="utf-8") as f: f.write("".join(lines))
    if CRYPTO: write(brain.F, brain.summary(now))  # this one runs day and night
    return s
def report(s=None):
    s = s or read(F, None) or fresh(); return f"{'Crypto learner' if CRYPTO else 'Day trader'}: €{s['equity']:.2f} from €{START:.0f}, leverage {s.get('leverage', 0)}x, {len(s['positions'])} open, {s['trades']} trades closed ({s['won']} won), {s['followed']} ideas finished, {len(s['ideas'])} running. Run {len(s.get('runs', [])) + 1}." + "".join(f"\n  {w}: €{a['equity']:.2f}, {len(a['positions'])} open, {a['trades']} closed ({a['won']} won), run {len(a.get('runs', [])) + 1}" for w, a in s.get("team", {}).items())
if __name__ == "__main__":
    if "--crypto" in sys.argv: use_crypto()
    if "--report" in sys.argv: print(report()); sys.exit()
    try: os.close(os.open(LOCK, os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        if time.time() - LOCK.stat().st_mtime < 240: sys.exit()  # the last start is still busy
        LOCK.touch()
    try:
        t0 = time.time(); s = tick()
        while s["market_open"] and "--once" not in sys.argv and time.time() - t0 < 85: time.sleep(28); s = tick()  # Hermes starts it every one to two minutes; this fills the gap
        if "--once" in sys.argv: print(report(s))
    finally: LOCK.unlink(missing_ok=True)
