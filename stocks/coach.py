"""The coach of both markets. Once a day, and soon after a trader went broke, it reads what each skill earned on stocks and on coins, retires versions that keep losing, and asks the local Qwen for new numbers to try. A new version starts from zero in both markets and has to prove itself like every other one.
It can only pick numbers inside the limits in skills.py: no code, no money rules, no leverage. Paper only.
  coach.py [--force]"""
import json, os, re, sys, time
import brain, day, news, skills
NEW, RETIRE_N, RETIRE_BLOCKS = 4, 300, 20
def score(mem, vid):
    """(results, separate quarter-hours, average % per trade) of one version over all its kinds."""
    n, s, B = 0, 0.0, set()
    for k, b in mem.items():
        if k.rsplit(", ", 2)[0] == vid:
            for q, x in b.items(): n += x[0]; s += x[1]; B.add(q)
    return n, len(B), 100 * s / n if n else 0.0
def question(M, V, runs=(), extra=None):
    T = []; x = extra or {}
    for n, (_, text, L) in skills.SKILLS.items():
        T.append(f"{n}: {text}. Limits: " + ", ".join(f"{k} {l} to {h}" for k, (_, l, h) in L.items()))
        for v in V:
            if v["skill"] == n: T.append(f"   version '{v['id']}' {json.dumps(v['numbers'])}: " + "; ".join(f"{m} {r[0]} results, average {r[2]:+.3f}%" for m, mem in M.items() for r in [score(mem, v["id"])]))
    if x.get("exits"): T.append("Results by way of closing: " + "; ".join(f"{e['name']} {e['avg_pct']:+.3f}% ({e['n']})" for e in x["exits"]))
    if x.get("slow"): T.append("The slow news trader (days, stocks): " + "; ".join(f"{e['name']} {e['avg_pct']:+.2f}% ({e['n']})" for e in x["slow"]))
    O = [b for b in x.get("board", []) if not b.get("fast") and b.get("closed")]
    if O: T.append("Slower accounts: " + "; ".join(f"{b['name']} {b['closed']} trades, {b['won']} won" for b in O))
    T += [f"The {r['who']} trader lost all its money in {r['trades']} trades. It lost the most with: " + "; ".join(f"{k} ({v:+.2f} euro)" for k, v in r["worst"]) + ". Learn from this." for r in list(runs)[-3:]]
    return ("You coach paper trading programs that share one memory and make trades of 5 minutes to 3 hours on stocks and coins. Averages are after costs. Each trade costs about 0.1%, so bigger and rarer moves often work better than small ones. Below are the skills, the limits of their numbers, and the results of each version.\n\n" + "\n".join(T) +
        f"\n\nSuggest {NEW} new versions that could do better. Change one or two numbers clearly, and stay inside the limits. Give all numbers of the skill. Answer only with a JSON list like [{{\"skill\": \"breakout\", \"numbers\": {{\"minutes\": 60, \"edge\": 0.001}}, \"why\": \"short reason\"}}].")
def parse(t):
    m = re.search(r"\[.*\]", t or "", re.S)
    try: x = json.loads(m.group(0)) if m else []
    except ValueError: return []
    return [i for i in x if isinstance(i, dict)] if isinstance(x, list) else []
def coach(M, mine, now, ask, runs=(), extra=None):
    """M: {market: memory}, mine: the coach's versions so far. Returns (all versions, notes)."""
    mine = [dict(v) for v in mine]; notes = []
    for v in mine:
        R = [(m, *score(mem, v["id"])) for m, mem in M.items()]; full = [r for r in R if r[1] >= RETIRE_N and r[2] >= RETIRE_BLOCKS]
        if not v.get("retired") and full and all(r[3] <= 0 for r in full): v["retired"] = int(now); notes.append(f"Retired {v['id']}: " + ", ".join(f"{r[3]:+.2f}% on average in {r[1]} results on {'coins' if r[0] == 'crypto' else r[0]}" for r in full) + ".")
    live = [v for v in skills.originals() + mine if not v.get("retired")]; tried = [(v["skill"], v["numbers"]) for v in skills.originals() + mine]; added = 0
    for i in parse(ask(question(M, live, runs, extra))):
        s = i.get("skill"); s = s if isinstance(s, str) else ""; q = skills.valid(s, i.get("numbers"))
        if not q or (s, q) in tried or added == NEW or sum(v["skill"] == s for v in live) >= skills.MAX_VERSIONS: continue
        v = dict(id=f"{s} v{1 + max([1] + [int(x['id'].rsplit(' v', 1)[1]) for x in mine if x['skill'] == s])}", skill=s, numbers=q, by="coach", since=int(now), why=re.sub(r"[^\w .,%+()-]", "", str(i.get("why", "")))[:160]); mine.append(v); live.append(v); tried.append((s, q)); added += 1; notes.append(f"New: {v['id']} with {', '.join(f'{k} {x}' for k, x in q.items())}. {v['why']}")
    return mine, notes or ["No useful new idea today."]
def main():
    now = time.time(); D = day.read(skills.F, {}); A = {m: day.read(p, None) for m, p in brain.ACC.items()}; M = {m: day.read(p, {}) for m, p in brain.MEM.items()}
    runs = sorted([dict(r, who=f"{m} {w}") for m, s in A.items() if s for w, a in [("steady", s)] + list(s.get("team", {}).items()) for r in a.get("runs", [])], key=lambda r: r["end"]); done = sum(s["followed"] for s in A.values() if s)
    if "--force" not in sys.argv and (time.strftime("%Y-%m-%d", time.gmtime(D.get("ran", 0))) == day.day(now) or done == D.get("followed", 0)) and len(runs) <= D.get("runs", 0): print("nothing to do"); return
    err = []
    def ask(q):
        try: return news.qwen(q, 900)
        except Exception as e: err.append(type(e).__name__); return ""
    V, notes = coach(M, D.get("versions", []), now, ask, runs, brain.summary(now, M))
    if err: notes = [n for n in notes if n.startswith("Retired")] + ["Qwen did not answer, so there are no new versions."]
    day.write(skills.F, dict(ran=D.get("ran", 0) if err else int(now), followed=D.get("followed", 0) if err else done, runs=D.get("runs", 0) if err else len(runs), versions=V, notes=[dict(t=int(now), text=n) for n in notes] + D.get("notes", [])[:40])); print("\n".join(notes)); sys.exit(1 if err else 0)
if __name__ == "__main__": main()
