"""Stock paper trader. Real prices, pretend money: €100 at the start, goal €1,000, like the crypto trader. No leverage, no short selling, no orders to anyone.
  engine.py            one tick: after the close it plans, during the session it fills the plan and marks prices
  engine.py --report   both accounts in words
Money is counted in euros and the euro/dollar rate is ignored, as in the crypto account."""
import json, os, sys, time
import broker, data, learn, risk, strategy
from pathlib import Path
HOME = data.HOME; F = HOME / "state.json"; J = HOME / "journal.jsonl"; START, GOAL = 100.0, 1000.0
STOPS = [HOME / "STOP"]; UNI = data.OLD + data.NEW; PARK, SPARE = ("SPY", "IEF"), .02  # idle money of Trend: the index in a healthy market, medium-term US bonds in a weak one
day = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))  # the US session always falls inside one UTC day
def fresh(): return dict(cash=START, equity=START, peak=START, day_start=START, day=None, positions={}, orders={"sell": [], "buy": []}, closed=0, won=0, realized=0.0)
def load():
    s = json.loads(F.read_text(encoding="utf-8")) if F.exists() else None
    if s:
        for k in strategy.RULES:
            if k not in s["accounts"]: s["accounts"][k] = dict(fresh(), since=int(time.time())); s["planned"] = None  # a new account needs a plan today
        return s
    return dict(since=int(time.time()), spy0=None, planned=None, market={}, accounts={k: fresh() for k in strategy.RULES}, curve=[], notes=[])
def save(s): t = F.with_suffix(".tmp"); t.write_text(json.dumps(s), encoding="utf-8"); os.replace(t, F)
def log(**r):
    with open(J, "a", encoding="utf-8") as f: f.write(json.dumps(r) + "\n")
def finished(bars, live, now):
    """Only days that are over: today's bar counts from 20 minutes after the close."""
    return [b for b in bars if day(b["t"]) < day(now) or (live.get("close") and day(live["close"]) == day(now) and now > live["close"] + 1200)]
def corporate(s, D):
    """Splits and dividends of what is held."""
    for k, a in s["accounts"].items():
        for sym, p in list(a["positions"].items()) + ([(a["park"]["sym"], a["park"])] if a.get("park") else []):
            for t, r in D.get(sym, {}).get("split", []):
                if t > p["events_to"]: p["qty"] *= r; p["price"] /= r; p["mark"] /= r; log(t=int(t), account=k, sym=sym, what="split", ratio=r)
            for t, v in D.get(sym, {}).get("div", []):
                if t > p["events_to"]: a["cash"] += v * p["qty"]; park = p is a.get("park"); a["realized"] += v * p["qty"] * park; p["dividends"] = p.get("dividends", 0) + v * p["qty"] * (not park); log(t=int(t), account=k, sym=sym, what="dividend", money=v * p["qty"])
            p["events_to"] = max([p["events_to"]] + [t for t, _ in D.get(sym, {}).get("split", []) + D.get(sym, {}).get("div", [])])
def learner_plan(s, *a):
    try: return learn.plan(*a)
    except Exception as e: s["learn_error"] = repr(e)[:200]; return [], []
def make_plan(s, now, D=None):
    D = D or data.many(["SPY", "IEF"] + UNI, rng="2y"); spy = D["SPY"]
    if "error" in spy: raise RuntimeError("no market data: " + spy["error"])
    B = {}; skipped = {}
    for x, d in D.items():
        b = finished(d.get("bars", []), spy["live"], now); w = [d["error"]] if "error" in d else data.bad(b)
        if w: skipped[x] = w[0]
        else: B[x] = b
    if "SPY" not in B: raise RuntimeError("market data not usable: " + skipped["SPY"])
    last = day(B["SPY"][-1]["t"]); ok = strategy.market_ok(B["SPY"]); S = {x: b for x, b in B.items() if x not in PARK and day(b[-1]["t"]) == last}
    corporate(s, D); s["market"] = {"healthy": ok, "spy": B["SPY"][-1]["c"], "spy_200": round(strategy.sma([b["c"] for b in B["SPY"]], 200), 2), "stocks_read": len(S), "skipped": skipped}
    try: learn.shadow_plan(S, ok, D, last, s["planned"], now); s.pop("learn_error", None)
    except Exception as e: s["learn_error"] = repr(e)[:200]  # learning may never stop the trading; the watchdog reports it
    for k, a in s["accounts"].items():
        if strategy.RULES[k].get("park"): a["park_want"] = PARK[0] if ok else PARK[1]
        held = {x: sum(day(b["t"]) >= p["day"] for b in S.get(x, [])) for x, p in a["positions"].items()}
        sells, buys = learner_plan(s, S, ok, a["positions"], held, now) if k == "learner" else strategy.plan(k, S, ok, held); n = strategy.RULES[k]["slots"]
        # a sell signal on a day this PC was off still counts
        for x, p in a["positions"].items():
            if x in S and x not in [y for y, _ in sells] and p.get("kind") != "news":
                miss = [i for i, b in enumerate(S[x]) if day(b["t"]) >= p["day"] and day(b["t"]) > (s["planned"] or "")][:-1]
                for i in miss:
                    if w := strategy.leave(p.get("kind", k), S[x][:i + 1], sum(day(b["t"]) >= p["day"] for b in S[x][:i + 1])): sells.append((x, w + " (while this PC was off)")); break
        free = n - len(a["positions"]) + len(sells)
        a["orders"] = {"sell": [{"sym": x, "why": w} for x, w in sells], "buy": [{"sym": x, "why": w, "close": S[x][-1]["c"], **({"kind": q[0]} if q else {})} for x, w, *q in buys[:free + 3]]}; a["signals"] = len(buys)
    s["planned"] = last; s["planned_at"] = int(now)
def unpark(a, k, B, q, now, money=None):
    """Sell the parked fund, or just enough of it to have `money` in cash."""
    p = a["park"]; need = p["qty"] if money is None else min(p["qty"], max(0, money - a["cash"]) / (q["price"] * (1 - B.SLIP)))
    if need <= 0: return
    r = B.sell(p["sym"], need, q["price"]); part = need / p["qty"]; got = r["qty"] * r["price"]; pnl = got - p["cost"] * part; a["cash"] += got; a["realized"] += pnl; p["cost"] *= 1 - part; p["qty"] -= need
    log(t=int(now), account=k, sym=p["sym"], what="unpark", price=r["price"], qty=r["qty"], pnl=pnl, why="the market changed" if money is None else "money needed for a stock")
    if p["qty"] < 1e-9: a["park"] = None
def fill(s, live, now, B=broker.connect(), quote=None):
    """Sells first, then buys, at the latest real price. An order is removed as it is filled, so it can never fill twice."""
    quote = quote or (lambda x: data.chart(x, "5m", "1d")["live"]); stop = any(p.exists() for p in STOPS)
    for k, a in s["accounts"].items():
        n = strategy.RULES[k]["slots"]
        for o in list(a["orders"]["sell"]):
            p = a["positions"].get(o["sym"])
            if not p: a["orders"]["sell"].remove(o); continue
            q = quote(o["sym"])
            if now - q["ts"] > risk.LIMIT["quote_age_s"]: continue
            r = B.sell(o["sym"], p["qty"], q["price"]); got = r["qty"] * r["price"]; pnl = got - p["cost"] + p.get("dividends", 0)
            a["cash"] += got; a["realized"] += pnl; a["closed"] += 1; a["won"] += pnl > 0; del a["positions"][o["sym"]]; a["orders"]["sell"].remove(o)
            log(t=int(now), account=k, sym=o["sym"], what="sell", price=r["price"], qty=r["qty"], pnl=pnl, pct=100 * pnl / p["cost"], entry=p["price"], opened=p["opened"], why=o["why"], why_in=p["why"])
        pq = quote(a["park"]["sym"]) if a.get("park") and (a["park"]["sym"] != a.get("park_want") or a["orders"]["buy"]) else None; fair = pq and now - pq["ts"] <= risk.LIMIT["quote_age_s"]
        if fair and a["park"]["sym"] != a.get("park_want"): unpark(a, k, B, pq, now)
        for o in list(a["orders"]["buy"]):
            if o["sym"] in a["positions"]: a["orders"]["buy"].remove(o); continue
            if len(a["positions"]) >= n: a["orders"]["buy"] = []; break
            q = quote(o["sym"]); want = a["equity"] / n; parked = a["park"]["qty"] * pq["price"] * (1 - B.SLIP) if a.get("park") and fair else 0; have = a["cash"] + parked; money = min(want, have - 1e-9 * bool(parked)); no = risk.why_no_buy({**a, "cash": have}, money, q, o["close"], now, stop); a["orders"]["buy"].remove(o)
            if no: log(t=int(now), account=k, sym=o["sym"], what="refused", why=no); continue
            if money > a["cash"]: unpark(a, k, B, pq, now, money); money = min(money, a["cash"])
            r = B.buy(o["sym"], money, q["price"]); a["cash"] -= money
            a["positions"][o["sym"]] = dict(qty=r["qty"], price=r["price"], cost=money, mark=q["price"], opened=int(now), day=day(now), why=o["why"], events_to=int(now), **({"kind": o["kind"]} if "kind" in o else {}))
            log(t=int(now), account=k, sym=o["sym"], what="buy", price=r["price"], qty=r["qty"], money=money, why=o["why"])
        w = a.get("park_want"); idle = a["cash"]
        if w and not stop and idle > max(risk.LIMIT["min_order"], SPARE * a["equity"]) and not (a.get("park") and a["park"]["sym"] != w):
            q = quote(w)
            if now - q["ts"] <= risk.LIMIT["quote_age_s"]:
                r = B.buy(w, idle, q["price"]); p = a.get("park") or dict(sym=w, qty=0.0, cost=0.0, opened=int(now), events_to=int(now)); p["qty"] += r["qty"]; p["cost"] += idle; p["price"] = p["cost"] / p["qty"]; p["mark"] = q["price"]; a["park"] = p; a["cash"] = 0.0
                log(t=int(now), account=k, sym=w, what="park", price=r["price"], qty=r["qty"], money=idle, why="no stock to buy: " + ("healthy market, hold the index" if w == "SPY" else "weak market, hold bonds"))
def mark(s, now, L):
    for a in s["accounts"].values():
        for x, p in a["positions"].items():
            if L.get(x, {}).get("price"): p["mark"] = L[x]["price"]; p["seen"] = L[x]["ts"]
        k = a.get("park")
        if k and L.get(k["sym"], {}).get("price"): k["mark"] = L[k["sym"]]["price"]; k["seen"] = L[k["sym"]]["ts"]
        a["equity"] = a["cash"] + sum(p["qty"] * p["mark"] for p in a["positions"].values()) + (k["qty"] * k["mark"] if k else 0); a["peak"] = max(a["peak"], a["equity"])
        if a["day"] != day(now): a["day"], a["day_start"] = day(now), a["equity"]
def tick(now=None):
    now = now or time.time(); s = load(); spy = data.chart("SPY", "5m", "1d")["live"]; op = risk.market_open(spy, now); s["market_open"] = op; s["next_open"] = spy["open"] if spy["open"] > now else None
    d = [b for b in finished(data.chart("SPY", rng="5d")["bars"], spy, now)]
    if not d: raise RuntimeError("no finished trading day in the data")
    if s["planned"] != day(d[-1]["t"]): make_plan(s, now); save(s)
    held = sorted({x for a in s["accounts"].values() for x in list(a["positions"]) + ([a["park"]["sym"]] if a.get("park") else [])})
    look = lambda L: {x: r["live"] for x, r in data.many(L, interval="5m", rng="1d").items() if "live" in r}
    if op or not s.get("ts"): mark(s, now, look(held))
    if op:
        if not s["spy0"]: s["spy0"] = spy["price"]; s["since"] = int(now)
        try:
            a = s["accounts"].get("learner", fresh()); sells, buys, done = learn.session(a["positions"], look, now); s.pop("learn_fill_error", None)
            a["orders"]["sell"] += [{"sym": x, "why": w} for x, w in sells if x not in [o["sym"] for o in a["orders"]["sell"]]]; a["orders"]["buy"] = [{"sym": x, "why": w, "kind": k, "close": c} for x, w, k, c in buys] + a["orders"]["buy"]
        except Exception as e: s["learn_fill_error"] = repr(e)[:200]
        try: fill(s, spy, now)
        finally: mark(s, now, {}); save(s)
    if op or not s["curve"]: s["curve"] = (s["curve"] + [[int(now)] + [round(s["accounts"][k]["equity"], 3) for k in ("trend", "swing")] + [round(START * spy["price"] / (s["spy0"] or spy["price"]), 3), round(s["accounts"]["learner"]["equity"], 3)]])[-6000:]
    try: s["learned"] = learn.summary()
    except Exception as e: s["learn_error"] = repr(e)[:200]
    s["ts"] = int(now); s["spy"] = spy["price"]; save(s); return s
def report(s=None):
    s = s or load(); L = [f"Market {'open' if s.get('market_open') else 'closed'}, {'healthy' if s['market'].get('healthy') else 'weak'}. Signals from {s['planned']}, {s['market'].get('stocks_read')} stocks read."]
    for k, a in s["accounts"].items():
        L.append(f"{strategy.RULES[k]['name']}: €{a['equity']:.2f} from €{START:.0f} (goal €{GOAL:.0f}). Closed {a['closed']}, won {a['won']}. Holding: " + (", ".join(f"{x} {100 * (p['mark'] / p['price'] - 1):+.1f}%" for x, p in a["positions"].items()) + (f" and {a['park']['sym']} with idle money" if a.get("park") else "") or "nothing") + ". Next: " + (", ".join(["sell " + o["sym"] for o in a["orders"]["sell"]] + ["buy " + o["sym"] for o in a["orders"]["buy"]]) or "no orders"))
    if s["spy0"]: L.append(f"Simply holding the index: €{START * s['spy'] / s['spy0']:.2f}")
    return "\n".join(L)
if __name__ == "__main__":
    if "--report" in sys.argv: print(report())
    else: print(report(tick())); print("stock tick finished")
