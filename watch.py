#!/usr/bin/env python3
"""Watches both traders. Reads their files and public prices, changes nothing, trades nothing. Every 15 minutes -> trade_watch.json (now), trade_watch_log.jsonl (every change).
  watch.py          one round, always ends with "watch finished"
  watch.py --check  one round, exit code 1 if there is a problem (the AI team's daily check, which turns a problem into a repair job)
States: ok; attention = look at it when convenient; problem = the numbers cannot be trusted or a trader is not working."""
import json, os, sys, time, urllib.request
from pathlib import Path
LAB = Path(os.environ.get("WATCH_LAB") or Path(__file__).resolve().parent); OUT, LOG = LAB / "trade_watch.json", LAB / "trade_watch_log.jsonl"
def J(p, d=None):
    for _ in range(3):  # a file may be in the middle of being replaced
        try: return json.loads((LAB / p).read_text(encoding="utf-8"))
        except (OSError, ValueError): time.sleep(.2)
    return d
def lines(p):
    try: return [json.loads(x) for x in (LAB / p).read_text(encoding="utf-8").splitlines() if x.startswith("{")]
    except (OSError, ValueError): return []
def ask(url, body=None): return json.load(urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode() if body else None, {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}), timeout=15))
def crypto(name, d, late, hold_h, mids, now):
    st, m, R = J(d + "paper_portfolio.json"), J(d + "performance_metrics.json", {}), [r for r in lines(d + "trade_journal.jsonl") if "r_multiple" in r]; bad, warn = [], []
    if not st: return dict(state="problem", text="its account file cannot be read"), None
    a = (now - m.get("last_tick_ts", 0)) / 60
    if a > late: bad.append(f"has not run for {a:.0f} minutes")
    P = st["open_positions"]; want = st["starting_balance"] + sum(r["pnl_usd"] for r in R)
    if abs(want - st["current_balance"]) > .02: bad.append(f"balance {st['current_balance']:.2f} but the closed trades add up to {want:.2f}")
    if len(R) != st["closed_trades"]: bad.append(f"{st['closed_trades']} closed trades counted, {len(R)} written down")
    if m.get("total_entries") is not None and m["total_entries"] != len(P) + len(R): warn.append(f"{m['total_entries']} trades opened, but {len(P)} open and {len(R)} closed")
    if len({p["coin"] for p in P}) != len(P): bad.append("the same coin is open twice")
    if len(P) > 3 or max([sum(p["side"] == s for p in P) for s in ("LONG", "SHORT")]) > 2: bad.append("more positions than the rules allow")
    if sum(p["notional"] for p in P) > 4.05 * st["current_balance"]: bad.append("more borrowed than the rules allow")
    eq = st["current_balance"]
    for p in P:
        x = 1 if p["side"] == "LONG" else -1; px = float(mids.get(p["coin"]) or 0)
        if not px: warn.append(f"no price for {p['coin']}"); continue
        eq += p["realized"] + x * (px - p["entry"]) * p["qty_open"] - px * p["qty_open"] * .00045
        if x * (px - p["sl"]) < -.004 * px and now - p["last_checked_ms"] / 1000 > 900: bad.append(f"{p['coin']} is past its stop and still open")
        if now - p["entry_ts"] > hold_h * 3600 + 2400: bad.append(f"{p['coin']} is open longer than the {hold_h}-hour limit")
        if now - p["last_checked_ms"] / 1000 > (late + 15) * 60: warn.append(f"{p['coin']} prices not checked for {(now - p['last_checked_ms'] / 1000) / 60:.0f} minutes")
    if eq <= .6 * st["starting_balance"]: bad.append("lost 40%: it has stopped buying")
    elif eq <= .8 * st["starting_balance"]: warn.append("down 20% or more from the start")
    v = [r["r_multiple"] for r in R]; n = len(v); avg = sum(v) / n if n else 0; se = (sum((x - avg) ** 2 for x in v) / (n - 1)) ** .5 / n ** .5 if n > 1 else 0
    return dict(state="problem" if bad else "attention" if warn else "ok", text="; ".join(bad + warn) or f"runs on time, {n} closed trades add up"), dict(name=name, market="crypto", equity=round(eq, 2), closed=n, won=sum(x > 0 for x in v), avg_r=round(avg, 3), sure=n >= 30 and abs(avg) > 2 * se)
def slow(name, d, now):
    s = J(d + "/state.json")
    if not s: return dict(state="attention", text="has not run yet"), None
    a = (now - s["ts"]) / 3600; return dict(state="problem" if a > 26 else "attention" if a > 13 else "ok", text=f"last calculated {a:.1f} hours ago"), dict(name=name, market="crypto", equity=s["equity"], closed=None, won=None, avg_r=None, sure=False)
def stocks(now):
    s = J("stocks/state.json"); bad, warn, rows = [], [], []
    if not s: return dict(state="problem", text="its account file cannot be read"), []
    Y = lines("stocks/journal.jsonl"); a = (now - s["ts"]) / 60; op = s.get("market_open")
    if a > 25: bad.append(f"has not run for {a:.0f} minutes")
    if op and now - time.mktime(time.strptime(s["planned"] or "2000-01-01", "%Y-%m-%d")) > 5 * 86400: bad.append(f"still uses signals of {s['planned']}")
    if len((s.get("market") or {}).get("skipped") or {}) > 9: warn.append(f"{len(s['market']['skipped'])} stocks could not be read")
    for k, slots in (("trend", 5), ("swing", 5), ("learner", 10)):
        A = s["accounts"].get(k)
        if not A: continue
        P = A["positions"]; pk = A.get("park"); N = k.capitalize(); worth = A["cash"] + sum(p["qty"] * p["mark"] for p in P.values()) + (pk["qty"] * pk["mark"] if pk else 0)
        if abs(worth - A["equity"]) > .02: bad.append(f"{N}: worth {A['equity']:.2f} written, {worth:.2f} counted")
        paid, had = A["cash"] + sum(p["cost"] for p in P.values()) + (pk["cost"] if pk else 0), 100 + A["realized"] + sum(p.get("dividends", 0) for p in P.values())
        if abs(paid - had) > .02: bad.append(f"{N}: {paid:.2f} in cash and purchases, but {had:.2f} from start money and results")
        if A["cash"] < -.01: bad.append(f"{N} spent money it does not have")
        if len(P) > slots: bad.append(f"{N} holds {len(P)} stocks, {slots} allowed")
        n = {}
        for r in Y:
            if r.get("account") == k and r["what"] in ("buy", "sell"): n[r["sym"]] = n.get(r["sym"], 0) + (1 if r["what"] == "buy" else -1)
        if {x for x, v in n.items() if v} != set(P): bad.append(f"{N}: the journal and the holdings differ")
        if op and a < 25: old = [x for x, p in P.items() if now - p.get("seen", p["opened"]) > 3600]; old and warn.append(f"{N}: no fresh price for {', '.join(old[:4])}")
        if A["equity"] < .7 * A["peak"]: bad.append(f"{N} is down 30% from its top: it has stopped buying")
        rows.append(dict(name=N, market="stocks", equity=round(A["equity"], 2), closed=A["closed"], won=A["won"], avg_r=None, sure=False))
    for k in ("learn_error", "learn_fill_error"):
        if s.get(k): bad.append("the learning part failed: " + s[k][:100])
    return dict(state="problem" if bad else "attention" if warn else "ok", text="; ".join(bad + warn) or f"runs on time, money and trades add up, {'market open' if op else 'market closed'}"), rows
def daytrader(now, f="stocks/day.json", j="stocks/day_journal.jsonl", most=5, name="Day trader", market="stocks"):
    s = J(f); bad, warn = [], []
    if not s: return dict(state="problem", text="its account file cannot be read"), None
    a = (now - s["ts"]) / 60; team = [("steady", s)] + list(s.get("team", {}).items()); sums = {}
    for r in lines(j): w = r.get("who", "steady"); sums[w] = sums.get(w, 0) + r["pnl"]
    if a > 6: bad.append(f"has not run for {a:.0f} minutes")
    for w, x in team:
        P = x["positions"].values(); want = 100 + x.get("added", 0) + sums.get(w, 0)
        if abs(want - x["balance"]) > .02 + .0001 * x["trades"]: bad.append(f"{w}: balance {x['balance']:.2f} but the closed trades add up to {want:.2f}")
        if sum(p["size"] for p in P) > 1.06 * most * max(x["equity"], .01): bad.append(f"{w}: more leverage than {most}x")
        if a <= 6 and any(now - p["opened"] > p["hold"] * 60 + 900 for p in P): bad.append(f"{w}: a trade is open longer than planned")
        if x["equity"] < .9: bad.append(f"{w} is broke but did not start a new run")
    n = sum(x["trades"] for _, x in team); return dict(state="problem" if bad else "attention" if warn else "ok", text="; ".join(bad + warn) or f"{len(team)} traders run on time, {n} closed trades add up"), dict(name=name, market=market, equity=round(s["equity"], 2), closed=s["trades"], won=s["won"], avg_r=None, sure=False, fast=True)
def sprint(now):
    c, st, R = J("sprint_account/compare.json"), J("sprint_account/paper_portfolio.json"), J("sprint_account/runs.json", {}); bad = []
    if not c or not st: return dict(state="problem", text="its account file cannot be read"), None
    a = (now - c["ts"]) / 60; want = 100 + sum(r["pnl_usd"] for r in lines("sprint_account/trade_journal.jsonl") if "r_multiple" in r and r["timestamp"] >= R.get("start", 0)); P = st["open_positions"]
    if a > 40: bad.append(f"has not run for {a:.0f} minutes")
    if abs(want - st["current_balance"]) > .02: bad.append(f"balance {st['current_balance']:.2f} but the closed trades add up to {want:.2f}")
    if len({p["coin"] for p in P}) != len(P): bad.append("the same coin is open twice")
    if len(P) > 5 or any(p["leverage"] > 10.05 for p in P): bad.append("more than its rules allow")
    if c["equity"] < 8: bad.append("is broke but did not start a new run")
    return dict(state="problem" if bad else "ok", text="; ".join(bad) or f"runs on time, {st['closed_trades']} closed trades add up, run {c['run']}"), dict(name="Crypto, sprint", market="crypto", equity=c["equity"], closed=c["closed"], won=c["won"], avg_r=None, sure=False)
def brain(now):
    b = J("stocks/brain.json", {"ts": 0}); a = (now - b["ts"]) / 60; k = J("stocks/brain_skills.json", None)
    if a > 10: return dict(state="problem", text=f"the shared memory was last updated {a:.0f} minutes ago")
    if k is None: return dict(state="problem", text="the coach's file cannot be read")
    c = (now - k.get("ran", 0)) / 3600; return dict(state="attention" if c > 50 else "ok", text=f"{sum(b['results'].values())} results in one memory, coach was here {c:.0f} hours ago")
def news(now):
    N = J("stocks/news.json", {"ts": 0}); a = (now - N["ts"]) / 60
    return dict(state="attention" if a > 50 or len(N.get("failed", [])) > 5 else "ok", text=f"last read {a:.0f} minutes ago, {N.get('with_news', 0)} stocks with news" + (f", {N['left']} still to judge" if N.get("left") else ""))
def prices(mids, now):
    try: bad = [c for c in ("BTC", "ETH", "SOL") if abs(float(ask(f"https://api.binance.com/api/v3/ticker/price?symbol={c}USDT")["price"]) / float(mids[c]) - 1) > .01]
    except Exception: return dict(state="attention", text="the second price source did not answer")
    return dict(state="problem", text="prices differ more than 1% between two exchanges: " + ", ".join(bad)) if bad else dict(state="ok", text="two exchanges agree on the prices")
def round_(now=None, mids=None):
    now = now or time.time(); C, B = {}, []
    try: mids = mids if mids is not None else ask("https://api.hyperliquid.xyz/info", {"type": "allMids"})
    except Exception: mids = {}
    for i, l, a in (("main", "Crypto, main", ("", 20, 12)), ("fast", "Crypto, fast", ("fast_account/", 25, 8)), ("patient", "Crypto, patient", ("patient_account/", 40, 12))):
        if i != "main" and not (LAB / a[0]).exists(): continue
        c, r = crypto(l, *a, mids, now) if mids else (dict(state="attention", text="no prices from the exchange just now"), None); C[i] = dict(c, label=l); r and B.append(r)
    for i, l, d in (("btc50", "Bitcoin 50-day", "btc50"), ("btc50s", "Bitcoin 50-day, sized", "btc50s")): c, r = slow(l, d, now); C[i] = dict(c, label=l); r and B.append(r)
    c, r = stocks(now); C["stocks"] = dict(c, label="Stocks, 3 accounts"); B += r; C["news"] = dict(news(now), label="News reader")
    if (LAB / "stocks/day.json").exists(): c, r = daytrader(now); C["day"] = dict(c, label="Stocks, fast team"); r and B.append(r)
    if (LAB / "stocks/coin_day.json").exists(): c, r = daytrader(now, "stocks/coin_day.json", "stocks/coin_journal.jsonl", 40, "Crypto learner", "crypto"); C["coinday"] = dict(c, label="Crypto, fast team"); r and B.append(r)
    if (LAB / "sprint_account/compare.json").exists(): c, r = sprint(now); C["sprint"] = dict(c, label="Crypto, sprint"); r and B.append(r)
    if (LAB / "stocks/brain_skills.json").exists(): C["brain"] = dict(brain(now), label="Shared brain and coach")
    if mids: C["prices"] = dict(prices(mids, now), label="Crypto prices")
    w = {c["state"] for c in C.values()}; return dict(ts=int(now), state="problem" if "problem" in w else "attention" if "attention" in w else "ok", checks=[dict(c, id=k) for k, c in C.items()], board=B)
def main():
    old = {c["id"]: c for c in J(OUT.name, {"checks": []})["checks"]} if OUT.exists() else {}; r = round_()
    for c in r["checks"]:
        o = old.get(c["id"], {}); c["since"] = o.get("since", r["ts"]) if o.get("state") == c["state"] else r["ts"]
        if o.get("state", "ok") != c["state"]:
            with open(LOG, "a", encoding="utf-8") as f: f.write(json.dumps(dict(t=r["ts"], id=c["id"], was=o.get("state"), now=c["state"], text=c["text"])) + "\n")
        print(f"{c['state']:9} {c['label']}: {c['text']}")
    t = OUT.with_suffix(".tmp"); t.write_text(json.dumps(r), encoding="utf-8"); os.replace(t, OUT); print("watch finished"); return r
if __name__ == "__main__":
    r = main(); sys.exit("--check" in sys.argv and r["state"] == "problem")
