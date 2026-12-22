"""One brain for both markets. All eight fast traders (four on stocks, four on coins) write their results into two memories with the same kinds of trades. The brain compares them, measures how far one market's lessons hold in the other, and gives each market the other's experience as a head start.
A market's own results always count in full. The other market's count only as much as the two have agreed so far. More than 2x leverage needs proof in the own market.
brain.json is the readable summary for the panel and the coach."""
import json, re
import data
F, H = data.HOME / "brain.json", data.HOME
COST = dict(stocks=.0005, crypto=.00065); MEM = dict(stocks=H / "day_learned.json", crypto=H / "coin_learned.json"); ACC = dict(stocks=H / "day.json", crypto=H / "coin_day.json")
START_TRUST, SURE, SURE_BLOCKS, FEW = .25, 40, 10, 12
other = lambda m: "crypto" if m == "stocks" else "stocks"
def read(p, d):
    try: return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError): return d
def stats(mem, k, cost=0.0):
    """(results, separate quarter-hours, average before costs, uncertainty) as fractions"""
    B = list(mem.get(k, {}).values()); n = sum(b[0] for b in B)
    if not n: return 0, 0, 0.0, 0.0
    A = [b[1] / b[0] for b in B]; m = sum(A) / len(A); return n, len(B), sum(b[1] for b in B) / n + 2 * cost, (sum((x - m) ** 2 for x in A) / max(1, len(A) - 1) / len(A)) ** .5
def trust(S, C):
    """0 to 1: how well the averages of the same kinds agree between the markets (correlation before costs). A quarter until twelve kinds can be compared."""
    P = [(a[2], b[2]) for k in S if k in C for a, b in [(stats(S, k, COST["stocks"]), stats(C, k, COST["crypto"]))] if min(a[0], b[0]) >= 20 and min(a[1], b[1]) >= 5]; n = len(P)
    if n < FEW: return START_TRUST, n
    x, y = sum(p[0] for p in P) / n, sum(p[1] for p in P) / n; u, v = sum((p[0] - x) ** 2 for p in P), sum((p[1] - y) ** 2 for p in P); return (max(0.0, min(1.0, sum((p[0] - x) * (p[1] - y) for p in P) / (u * v) ** .5)) if u and v else START_TRUST), n
def hints(market, own, foreign):
    """A function kind -> (weight in results, expected % after this market's costs, clearly losing over there)"""
    t, _ = trust(own, foreign) if market == "stocks" else trust(foreign, own); memo = {}
    def f(k):
        if k not in memo:
            n, b, g, se = stats(foreign, k, COST[other(market)]); net = g - 2 * COST[market]; memo[k] = (t * min(n, 2 * SURE), 100 * net, t >= START_TRUST and n >= SURE and b >= SURE_BLOCKS and net + 2 * se < 0)
        return memo[k]
    return f
def group(M, f):
    G = {}
    for mem in M.values():
        for k, B in mem.items():
            g = G.setdefault(f(k), [0, 0.0]); g[0] += sum(b[0] for b in B.values()); g[1] += sum(b[1] for b in B.values())
    return sorted([dict(name=k, n=n, avg_pct=round(100 * s / n, 3)) for k, (n, s) in G.items() if n], key=lambda r: -r["avg_pct"])
def board():
    """Every trader that feeds the brain: the fast teams and, for the coach and the panel, the slower accounts."""
    B = []
    for m, p in ACC.items():
        s = read(p, {})
        for who, a in [("steady", s)] + list(s.get("team", {}).items()):
            if a.get("equity") is not None: B.append(dict(name=who, market=m, equity=round(a["equity"], 2), closed=a["trades"], won=a["won"], run=len(a.get("runs", [])) + 1, open=len(a["positions"]), leverage=a.get("leverage", 0), fast=True))
    for b in read(H.parent / "trade_watch.json", {}).get("board", []):
        if not b.get("fast"): B.append({k: b.get(k) for k in ("name", "market", "equity", "closed", "won", "avg_r")})
    return B
def slow_lessons():
    """The news Learner's own results per kind of idea: [fraction, time] pairs."""
    return [dict(name=k, n=len(v), avg_pct=round(100 * sum(x[0] for x in v) / len(v), 2)) for k, v in read(H / "learned.json", {}).items() if v]
def summary(now, M=None):
    M = M or {m: read(p, {}) for m, p in MEM.items()}; S, C = M["stocks"], M["crypto"]; t, n = trust(S, C); both = []
    for k in S:
        if k in C:
            a, b = stats(S, k), stats(C, k)
            if min(a[0], b[0]) >= 10: both.append(dict(kind=k, stocks=round(100 * a[2], 3), n_stocks=a[0], crypto=round(100 * b[2], 3), n_crypto=b[0]))
    part = lambda i: lambda k: k.rsplit(", ", 2)[i]
    return dict(ts=int(now), trust=round(t, 2), compared=n, results={m: sum(b[0] for B in x.values() for b in B.values()) for m, x in M.items()}, kinds={m: len(x) for m, x in M.items()}, both=sorted(both, key=lambda r: -(r["stocks"] + r["crypto"]))[:40], skills=group(M, part(0)), exits=group(M, part(2)), direction=group(M, part(1)), slow=slow_lessons(), board=board())
