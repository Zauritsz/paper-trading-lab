#!/usr/bin/env python3
"""Learning loop for the Qwen paper engine (PAPER ONLY - never touches real money or a broker).

What it does, once per run (daily):
 1. Journal post-mortem: reads trade_journal.jsonl (closed trades) and finds where losses concentrate
    (score points, side, setup, stop width, hold time, post-mortem tags).
 2. Turns that into candidate rule tightenings (only things the engine knows at entry time).
 3. Walk-forward test on Hyperliquid candles with the SAME evaluate()/simulate() code as backtest.py:
    every candidate must beat the CURRENT live rules (including rules learned earlier) on BOTH
    the first 60% (train) and the unseen last 40% (test): higher win rate AND expectancy (avg R) not lower,
    enough trades left, and a portfolio end balance not lower.
 4. Promotes at most one new rule per run into learned_rules.json, which paper_engine.evaluate() applies.
    Every promotion is backed up and logged; delete learned_rules.json to undo all learned rules.
Outputs: learning/learn_report.json (shown in the Command Center), learning/history.jsonl.

Usage: python learn_loop.py [days=50] [coins=20] [--dry-run]
"""
import json
import shutil
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

LAB = Path(__file__).resolve().parent
OUT = LAB / "learning"
OUT.mkdir(exist_ok=True)
RULES = LAB / "learned_rules.json"
args = [a for a in sys.argv[1:] if not a.startswith("--")]
DRY = "--dry-run" in sys.argv
DAYS = int(args[0]) if args else 50
NCOINS = int(args[1]) if len(args) > 1 else 20

sys.path.insert(0, str(LAB))
_argv = sys.argv
sys.argv = ["backtest.py", str(DAYS), str(NCOINS)]
import paper_engine as e  # noqa: E402
import backtest as bt  # noqa: E402
sys.argv = _argv
CFG = e.CFG
T0 = time.time()


# ----------------------------------------------------------------------------- 1. journal post-mortem
def journal_insights():
    rows = []
    for p in (LAB / "trade_journal_old.jsonl", LAB / "trade_journal.jsonl"):  # old: trades from before the last restart of the challenge
        if not p.exists():
            continue
        for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(ln)
            except Exception:
                continue
            if r.get("outcome") in ("WIN", "LOSS") and r.get("r_multiple") is not None:
                rows.append(r)
    out = {"closed": len(rows), "groups": {}}
    if not rows:
        return out, rows

    def grp(name, keyf):
        g = defaultdict(list)
        for r in rows:
            try:
                k = keyf(r)
            except Exception:
                k = None
            if k is not None:
                g[str(k)].append(r["r_multiple"])
        out["groups"][name] = sorted(({"key": k, "n": len(v), "win_rate": round(100 * sum(x > 0 for x in v) / len(v), 1),
                                       "avg_r": round(sum(v) / len(v), 3)} for k, v in g.items()), key=lambda x: -x["n"])

    grp("side", lambda r: r.get("direction"))
    grp("setup", lambda r: r.get("setup_type"))
    grp("score", lambda r: r.get("self_audit_score"))
    for pt in ("volume", "funding", "btc_aligned", "whales", "oi", "net_rr"):
        grp("pt_" + pt, lambda r, pt=pt: (r.get("pts") or {}).get(pt))
    grp("hold", lambda r: "<30m" if r["hold_mins"] < 30 else "<4h" if r["hold_mins"] < 240 else ">=4h")
    grp("postmortem", lambda r: (r.get("postmortem") or "none").split(" ")[0])
    w = [r["r_multiple"] for r in rows]
    out["overall"] = {"win_rate": round(100 * sum(x > 0 for x in w) / len(w), 1), "avg_r": round(sum(w) / len(w), 3)}
    # plain-language findings: groups with >=3 trades whose avg R is clearly below the overall
    finds = []
    for name, g in out["groups"].items():
        for x in g:
            if x["n"] >= 3 and x["avg_r"] < out["overall"]["avg_r"] - 0.4:
                finds.append(f"{name} = {x['key']}: {x['n']} trades, win {x['win_rate']}%, avg {x['avg_r']:+.2f}R (overall {out['overall']['avg_r']:+.2f}R)")
    out["findings"] = finds[:12]
    return out, rows


# ----------------------------------------------------------------------------- 2. candidates
def candidates(ins):
    """(id, description, rule dict, filter on a backtest signal). All are tightenings known at entry time."""
    C = [
        ("min_score_6", "only take setups scoring 6.0+", {"id": "min_score", "value": 6.0}, lambda s: s["score"] >= 6.0),
        ("min_score_6_5", "only take setups scoring 6.5+", {"id": "min_score", "value": 6.5}, lambda s: s["score"] >= 6.5),
        ("need_volume", "require the volume point (journal: 'thin confirmation' in most losses)", {"id": "require_pt", "key": "volume"}, lambda s: s["pts"].get("volume", 0) > 0),
        ("need_funding", "require the funding point", {"id": "require_pt", "key": "funding"}, lambda s: s["pts"].get("funding", 0) > 0),
        ("need_btc", "require the BTC-aligned point", {"id": "require_pt", "key": "btc_aligned"}, lambda s: s["pts"].get("btc_aligned", 0) > 0),
        ("net_rr_2_2", "require net reward:risk 2.2+", {"id": "min_net_rr", "value": 2.2}, lambda s: s["net_rr"] >= 2.2),
        ("stop_1_2", "skip stops tighter than 1.2% (fast-stop noise)", {"id": "min_stop_pct", "value": 0.012}, lambda s: s["stop_pct"] >= 0.012),
        ("stop_1_5", "skip stops tighter than 1.5%", {"id": "min_stop_pct", "value": 0.015}, lambda s: s["stop_pct"] >= 0.015),
        ("long_6_5", "longs need score 6.5+ (longs lose in back-tests)", {"id": "side_min_score", "side": "LONG", "value": 6.5}, lambda s: s["side"] != "LONG" or s["score"] >= 6.5),
        ("no_long", "shorts only", {"id": "side_off", "side": "LONG"}, lambda s: s["side"] != "LONG"),
        ("rsi_band", "long RSI <= 65, short RSI >= 35 (avoid stretched entries)", {"id": "rsi_band", "long_max": 65, "short_min": 35},
         lambda s: (s["rsi"] <= 65) if s["side"] == "LONG" else (s["rsi"] >= 35)),
    ]
    return C


# ----------------------------------------------------------------------------- 3. walk-forward test
def fetch(names):
    bars15, bars1h = DAYS * 96 + bt.W + 60, DAYS * 24 + 90

    def pull(c):
        for attempt in range(5):
            try:
                a = e.candles(c, "15m", bars15)
                time.sleep(0.3)
                return c, a, e.candles(c, "1h", bars1h)
            except Exception:
                time.sleep(1.5 * (attempt + 1))
        return c, None, None
    with ThreadPoolExecutor(max_workers=2) as ex:
        return {c: (a, b) for c, a, b in ex.map(pull, set(names) | {"BTC"})}


def collect(names, data):
    """Same loop as backtest.collect, but keeps the full setup so filters can use it."""
    btc15, btc1h = data["BTC"]
    out = []
    for coin in names:
        c15, c1h = data[coin]
        if not c15 or not isinstance(c1h, list):
            continue
        busy = -1
        ctx = {"funding": 0.0000125}
        for i in range(bt.W, len(c15) - 2):
            if i <= busy:
                continue
            t = c15[i]["T"]
            long1h = [x for x in c1h if x["T"] <= t][-240:]
            bh = [x for x in btc1h if x["T"] <= t][-bt.W:]
            if len(long1h) < 55 or len(bh) < 55:
                continue
            b4 = bt.trend4h([x for x in btc1h if x["T"] <= t][-240:])
            setup, _ = e.evaluate(coin, ctx, long1h, c15[i - bt.W + 1:i + 1], e.trend_state(bh), {}, None, None, b4)
            if not setup:
                continue
            res = bt.simulate(setup, c15, i)
            if not res:
                continue
            R, j, why = res
            busy = j
            out.append(dict(coin=coin, side=setup["side"], setup=setup["setup"], score=setup["score"], pts=dict(setup["pts"]),
                            rsi=setup["rsi"], net_rr=setup["net_rr"], stop_pct=setup["stop_pct"], t_in=t, t_out=c15[j]["T"], R=R, out=why))
    out.sort(key=lambda s: s["t_in"])
    return out


def summ(sg):
    if not sg:
        return {"n": 0, "win": 0.0, "avg_r": 0.0, "pf": 0.0}
    rs = [s["R"] for s in sg]
    w = [r for r in rs if r > 0]
    gl = -sum(r for r in rs if r <= 0)
    return {"n": len(rs), "win": round(100 * len(w) / len(rs), 2), "avg_r": round(sum(rs) / len(rs), 4),
            "pf": round(sum(w) / gl, 3) if gl else 9.99}


def evaluate_set(sigs, flt, split_t):
    sg = [s for s in sigs if flt(s)]
    tr, te = [s for s in sg if s["t_in"] < split_t], [s for s in sg if s["t_in"] >= split_t]
    eq, dd, taken = bt.portfolio(sg, "OLD") if sg else (100.0, 0.0, 0)
    return {"all": summ(sg), "train": summ(tr), "test": summ(te), "end": round(eq, 2), "max_dd": round(dd * 100, 1), "taken": taken}


def passes(c, base):
    ok_win = c["train"]["win"] > base["train"]["win"] + 0.5 and c["test"]["win"] > base["test"]["win"] + 0.5
    ok_exp = c["train"]["avg_r"] >= base["train"]["avg_r"] and c["test"]["avg_r"] >= base["test"]["avg_r"]
    ok_n = c["test"]["n"] >= max(30, 0.25 * base["test"]["n"])
    ok_eq = c["end"] >= base["end"]
    return ok_win and ok_exp and ok_n and ok_eq, {"win_up": ok_win, "expectancy_not_lower": ok_exp, "enough_trades": ok_n, "balance_not_lower": ok_eq}


def main():
    ins, _ = journal_insights()
    uni = bt.universe()
    names = [u[0] for u in uni]
    t_fetch = time.time()
    data = fetch(names)
    if not isinstance(data["BTC"][1], list):
        raise SystemExit("BTC candles failed to load")
    t_collect = time.time()
    sigs = collect(names, data)
    split_t = sigs[int(len(sigs) * 0.6)]["t_in"] if sigs else 0
    base = evaluate_set(sigs, lambda s: True, split_t)
    results = []
    for cid, desc, rule, flt in candidates(ins):
        r = evaluate_set(sigs, flt, split_t)
        ok, why = passes(r, base)
        results.append({"id": cid, "desc": desc, "rule": rule, "pass": ok, "checks": why, **r})
    # pairs of single passers (the best pair can beat the best single)
    singles = [x for x in results if x["pass"]]
    C = {c[0]: c for c in candidates(ins)}
    for i in range(len(singles)):
        for j in range(i + 1, len(singles)):
            a, b = C[singles[i]["id"]], C[singles[j]["id"]]
            r = evaluate_set(sigs, lambda s, a=a, b=b: a[3](s) and b[3](s), split_t)
            ok, why = passes(r, base)
            results.append({"id": a[0] + "+" + b[0], "desc": a[1] + " AND " + b[1], "rule": [a[2], b[2]], "pass": ok, "checks": why, **r})
    win = sorted((x for x in results if x["pass"]), key=lambda x: (x["test"]["avg_r"] - base["test"]["avg_r"]) + (x["test"]["win"] - base["test"]["win"]) / 100, reverse=True)
    promoted = None
    current = json.loads(RULES.read_text(encoding="utf-8")) if RULES.exists() else {"rules": [], "log": []}
    if win and not DRY:
        best = win[0]
        new = best["rule"] if isinstance(best["rule"], list) else [best["rule"]]
        have = {json.dumps(r, sort_keys=True) for r in current["rules"]}
        add = [r for r in new if json.dumps(r, sort_keys=True) not in have]
        if add:
            if RULES.exists():
                shutil.copy2(RULES, OUT / f"learned_rules.{datetime.now():%Y%m%d_%H%M%S}.bak.json")
            current["rules"] += add
            current["log"].append({"ts": int(time.time()), "added": add, "why": best["desc"],
                                   "base_test": base["test"], "new_test": best["test"], "base_end": base["end"], "new_end": best["end"]})
            current["updated"] = datetime.now(timezone.utc).isoformat()
            RULES.write_text(json.dumps(current, indent=2), encoding="utf-8")
            promoted = {"rules": add, "desc": best["desc"]}
    report = {"ts": int(time.time()), "days": DAYS, "coins": len(names), "signals": len(sigs), "split": "train = first 60% of signals, test = last 40% (unseen)",
              "base": base, "candidates": sorted(results, key=lambda x: -x["test"]["avg_r"]), "promoted": promoted, "dry_run": DRY,
              "active_rules": current["rules"], "journal": ins,
              "timing_s": {"fetch": round(t_collect - t_fetch, 1), "simulate": round(time.time() - t_collect, 1), "total": round(time.time() - T0, 1)},
              "note": "Paper only. A rule is promoted only if it beats the current live rules on both halves. Delete learned_rules.json to undo."}
    (OUT / "learn_report.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    with open(OUT / "history.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": report["ts"], "base_test": base["test"], "promoted": promoted, "passers": [x["id"] for x in win]}) + "\n")
    if promoted:
        with open(LAB / "strategy_improvements.md", "a", encoding="utf-8") as f:
            f.write(f"- {datetime.now():%Y-%m-%d} LEARNED (walk-forward passed): {promoted['desc']}\n")
    print(json.dumps({"base": base, "passers": [x["id"] for x in win], "promoted": promoted, "timing_s": report["timing_s"]}, indent=1))


if __name__ == "__main__":
    main()
