"""The Learner: trades today's market on paper and learns only from its own live results. It starts knowing nothing; no price history is used for training.
Ideas come from today's news (news.py, judged by the local Qwen) and from the two chart rules. EVERY idea on all 90 stocks is followed as a shadow trade at real live prices, costs included, bought or not, so it learns from far more trades than it can hold.
Ideas are sorted into a few kinds. The Learner tries a kind while it is new, keeps it while it makes money, and stops buying it after PROOF results with a loss on average. The shadow trades go on, so a kind can earn its way back. Ideas against bad news must first prove themselves.
It cannot change its own limits or code."""
import json, os, time
import data, news, strategy
H = data.HOME; MEM, SH, LES = H / "learned.json", H / "shadow.json", H / "lessons.jsonl"; COST, KINDS = .0005, ("trend", "swing"); KEEP, PROOF = 300, 20
NEWS = dict(days=3, stop=.05, max_move=.08)  # a news trade ends after 3 trading days, at -5%, or when the news turns bad
WORD = {"trend": "new high", "swing": "short dip"}
day = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))
def read(p, d):
    try: return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError: return d
def write(p, x): t = p.with_suffix(".tmp"); t.write_text(json.dumps(x), encoding="utf-8"); os.replace(t, p)
memory = lambda: read(MEM, {}); book = lambda: read(SH, {"open": {}, "new": {}, "closed": 0, "seen": {}})
def weekdays(a, b):
    """Trading days from date a to date b (holidays count as days, which only shortens a trade)."""
    f = lambda s: int(time.mktime(time.strptime(s + " 12", "%Y-%m-%d %H")) // 86400); return sum((d + 3) % 7 < 5 for d in range(f(a) + 1, f(b) + 1))
def kind_of(k, x, now, N): t = news.tone(x, now, N); v = t["tone"] if t else 0; return f"{WORD[k]}, {'good' if v > 0 else 'bad' if v < 0 else 'no'} news"
def verdict(mem, b):
    """(may buy, expected % per trade, words)"""
    R = [r[0] for r in mem.get(b, [])]; n = len(R); avg = sum(R) / n if n else 0.0; exp = 100 * avg * n / (n + PROOF); se = (sum((r - avg) ** 2 for r in R) / n) ** .5 / n ** .5 if n > 1 else 9
    if "bad" in b: ok = n >= PROOF and avg > 2 * se; return ok, exp, "proven" if ok else "watching only"
    return (True, exp, "still trying") if n < PROOF else (avg > 0, exp, "keeps buying" if avg > 0 else "stopped, it lost money")
def rank(mem, L):
    """L: [(kind, own rank, symbol, rule, reason)] -> [(symbol, reason, rule)] best first, only what may be bought, one per stock."""
    out, seen = [], set()
    for e, r, x, k, w, b, t in sorted((-verdict(mem, b)[1], r, x, k, w, b, verdict(mem, b)[2]) for b, r, x, k, w in L if verdict(mem, b)[0]):
        if x not in seen: seen.add(x); out.append((x, f"{b} ({t}, expected {-e:+.2f}%): {w}", k))
    return out
def plan(S, ok, positions, held, now):
    """The daily part: chart rules. News trades are handled during the session by news_tick()."""
    mem, N = memory(), news.read(); sells = [(x, w) for x, n in held.items() if x in S and positions[x].get("kind") != "news" and (w := strategy.leave(positions[x].get("kind", "swing"), S[x], n))]
    ideas = []
    for k in KINDS:
        E = sorted((e[0], x, e[1]) for x, e in ((x, strategy.entry(k, b, ok)) for x, b in S.items() if x not in positions) if e)
        ideas += [(kind_of(k, x, now, N), i, x, k, why) for i, (_, x, why) in enumerate(E)]
    return sells, rank(mem, ideas)
def shadow_plan(S, ok, D, last, planned, now):
    """After the close: which shadow trades end, which chart signals are new. Both are filled at the next live prices."""
    s, N = book(), news.read()
    for key, p in s["open"].items():
        k, x = key.split("|"); ev = D.get(x, {})
        for t, r in ev.get("split", []):
            if t > p["events_to"]: p["ratio"] *= r
        for t, v in ev.get("div", []):
            if t > p["events_to"]: p["div"] += v * p["ratio"]
        p["events_to"] = max([p["events_to"]] + [t for t, _ in ev.get("split", []) + ev.get("div", [])])
        if k not in KINDS or x not in S or p.get("exit"): continue
        for n, i in enumerate([i for i, b in enumerate(S[x]) if day(b["t"]) >= p["day"]], 1):
            if day(S[x][i]["t"]) > (planned or "") and (w := strategy.leave(k, S[x][:i + 1], n)): p["exit"] = w; break
    s["new"] = {f"{k}|{x}": dict(kind=kind_of(k, x, now, N), why=e[1]) for k in KINDS for x, b in S.items() if f"{k}|{x}" not in s["open"] and (e := strategy.entry(k, b, ok))}; write(SH, s)
def news_exit(p, price, x, now, N):
    if price * p.get("ratio", 1.0) <= p["price"] * (1 - NEWS["stop"]): return "down 5%"
    if weekdays(p["day"], day(now)) >= NEWS["days"]: return "three trading days are over"
    t = news.tone(x, now, N); return "the news turned " + ("bad" if p.get("tone", 1) > 0 else "good") if t and t["tone"] * p.get("tone", 1) < 0 else None
def session(positions, quotes, now, max_age=1500):
    """Every five minutes while the market is open. quotes(symbols) -> {symbol: live}. Fills shadow trades, learns, and returns the Learner's news sells and buys."""
    s, N = book(), news.read(); before = json.dumps(s); mem = memory(); done = []
    if now - N.get("ts", 0) > 5400: N = {"ts": 0, "stocks": {}}
    fresh = {x: t for x in list(N["stocks"]) if x in UNI and (t := news.tone(x, now, N)) and t["tone"] and t["newest"] > s["seen"].get(x, 0) and f"news|{x}" not in s["open"]}
    todo = [k for k, p in s["open"].items() if p.get("exit") or k.startswith("news|")] + list(s["new"]); mine = [x for x, p in positions.items() if p.get("kind") == "news"]
    Q = quotes(sorted({k.split("|")[1] for k in todo} | set(fresh) | set(mine))) if todo or fresh or mine else {}; good = lambda x: Q.get(x, {}).get("price") and now - (Q[x].get("ts") or 0) <= max_age
    for key in [k for k in todo if k in s["open"]]:
        k, x = key.split("|"); p = s["open"][key]
        if not good(x): continue
        w = p.get("exit") or news_exit(p, Q[x]["price"], x, now, N)
        if not w: continue
        r = (Q[x]["price"] * (1 - COST) * p["ratio"] + p["div"]) / (p["price"] * (1 + COST)) - 1; b = p["bucket"]; old = verdict(mem, b); mem[b] = (mem.get(b, []) + [[round(r, 5), int(now)]])[-KEEP:]; new = verdict(mem, b); s["closed"] += 1; del s["open"][key]
        done.append(dict(t=int(now), sym=x, kind=b, result_pct=round(100 * r, 2), opened=p["opened"], why_in=p["why"], why_out=w, before=round(old[1], 2), after=round(new[1], 2), results=len(mem[b]), now_=new[2], changed=old[2] != new[2]))
    add = lambda key, x, b, why, **z: s["open"].update({key: dict(price=Q[x]["price"], day=day(now), opened=int(now), bucket=b, why=why, ratio=1.0, div=0.0, events_to=int(now), **z)})
    for key in [k for k in todo if k in s["new"]]:
        x = key.split("|")[1]
        if good(x): n = s["new"].pop(key); add(key, x, n["kind"], n["why"])
    ideas = []
    for x, t in fresh.items():
        if not good(x) or not Q[x].get("prev"): continue
        m = Q[x]["price"] / Q[x]["prev"] - 1; b = f"{ {2: 'very good', 1: 'good', -1: 'bad', -2: 'very bad'}[t['tone']] } news, price {'up' if m > 0 else 'down'}"; why = f"{t['why']} (price {100 * m:+.1f}% today)"
        s["seen"][x] = t["newest"]
        if f"news|{x}" not in s["open"]: add(f"news|{x}", x, b, why, tone=t["tone"])
        if abs(m) <= NEWS["max_move"] and x not in positions: ideas.append((b, -abs(t["tone"]), x, "news", why))
    if done:
        write(MEM, mem)
        with open(LES, "a", encoding="utf-8") as f: f.writelines(json.dumps(d) + "\n" for d in done)
    if json.dumps(s) != before: write(SH, s)
    sells = [(x, w) for x in mine if good(x) and (w := news_exit(positions[x], Q[x]["price"], x, now, N))]
    return sells, [(x, w, k, Q[x]["prev"]) for x, w, k in rank(mem, ideas)], done
UNI = set(data.OLD + data.NEW)
def summary():
    """For the panel: what it has learned so far, all from live results."""
    m, s = memory(), book(); n = {}
    for p in s["open"].values(): n[p["bucket"]] = n.get(p["bucket"], 0) + 1
    R = [dict(kind=b, n=len(v), won=sum(r[0] > 0 for r in v), avg_pct=round(100 * sum(r[0] for r in v) / len(v), 2) if v else None, open=n.get(b, 0), state=verdict(m, b)[2]) for b in sorted(set(m) | set(n)) for v in [m.get(b, [])]]
    try: L = [json.loads(x) for x in LES.read_text(encoding="utf-8").splitlines()[-12:]][::-1]
    except FileNotFoundError: L = []
    return dict(following=len(s["open"]), finished=s["closed"], proof=PROOF, kinds=sorted(R, key=lambda r: (-r["n"], -r["open"])), lessons=L)
if __name__ == "__main__": print(json.dumps(summary(), indent=1))
