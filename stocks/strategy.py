"""Signals only: finished daily bars in, wishes out. Knows nothing about money or orders. The same rules as research.py (test_stocks.py compares them)."""
RULES = {
 "trend": dict(name="Trend", slots=5, park=True, text="Buys a stock at a new 55-day high while the market is healthy. Sells when it closes at a 20-day low. Idle money sits in the index, or in bonds when the market is weak."),
 "swing": dict(name="Swing", slots=5, max_days=15, text="Buys a short dip in a rising stock. Sells at the first bounce, usually after about 4 days."),
 "learner": dict(name="Learner", slots=10, text="Reads today's news and the charts, trades live prices, and learns only from its own results. It started knowing nothing.")}
sma = lambda c, n: sum(c[-n:]) / n
def rsi2(c):
    a = b = 0.0; p = c[0]
    for x in c: d = x - p; a += (max(d, 0) - a) / 2; b += (max(-d, 0) - b) / 2; p = x
    return 100 * a / max(a + b, 1e-12)
def market_ok(spy): c = [b["c"] for b in spy]; return c[-1] > sma(c, 200)
def entry(kind, bars, healthy):
    """(rank, reason) if this stock may be bought at the next open, else None. A lower rank goes first."""
    c = [b["c"] for b in bars]
    if len(c) < 210: return None
    if kind == "trend":
        top = max(b["h"] for b in bars[-55:])
        if healthy and c[-1] >= top * .999: m = c[-1] / c[-127] - 1; return -m, f"new 55-day high, {m:+.0%} in six months, market above its 200-day average"
    else:
        r = rsi2(c)
        if c[-1] > sma(c, 200) and r < 10: return r, f"short dip (RSI-2 at {r:.0f}) in a stock above its 200-day average"
def leave(kind, bars, held):
    """Reason to sell at the next open, else None. held = trading days since the purchase."""
    c = [b["c"] for b in bars]
    if kind == "trend": return "closed at a 20-day low" if c[-1] <= min(b["l"] for b in bars[-20:]) * 1.001 else None
    return "bounced above its 5-day average" if c[-1] > sma(c, 5) else "15 days without a bounce" if held >= RULES["swing"]["max_days"] - 1 else None
def plan(kind, D, healthy, holding):
    """D: sym -> finished bars. holding: sym -> days held. -> sells, buys (best first)."""
    out = [(s, leave(kind, D[s], n)) for s, n in holding.items() if s in D]; sells = [x for x in out if x[1]]
    buys = sorted((e[0], s, e[1]) for s, b in D.items() if s not in holding and (e := entry(kind, b, healthy)))
    return sells, [(s, w) for _, s, w in buys]
