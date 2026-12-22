"""Minute prices of 40 coins from Hyperliquid for the crypto learner. One question per round; the minutes are kept in a file and gaps are filled with the exchange's own minute candles."""
import json, os, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
import data
F = data.HOME / "coin_minutes.json"; UNI = "BTC ETH HYPE ZEC SOL NEAR XRP WLD XMR ENA TAO UNI kPEPE DOGE ADA AAVE SUI LTC BNB LINK ONDO LIT WLFI TRUMP INJ CRV ARB TRX JUP AVAX HBAR ZRO BCH GRAM DOT XLM FIL ASTER ICP FARTCOIN".split()
def ask(b): return json.load(urllib.request.urlopen(urllib.request.Request("https://api.hyperliquid.xyz/info", json.dumps(b).encode(), {"Content-Type": "application/json"}), timeout=15))
def merge(old, mids, start, now, fill, keep=None):
    """old: {coin: {t, c}}. keep collects coins that must wait for their missing minutes. Keeps today's minutes, asks fill(coin, since) where more than three minutes are missing, adds the newest price."""
    keep = {} if keep is None else keep; out = {}; asked = []
    def one(x):
        P = {t // 60: c for t, c in zip(old.get(x, {}).get("t", []), old.get(x, {}).get("c", [])) if t >= start}; m = int(now // 60); last = max(P, default=int(start // 60) - 1)
        if m - last > 3 and len(asked) < 22:  # the exchange allows only so many questions a minute; the rest is filled in the next round
          asked.append(x)
          try: P.update({int(t // 60): c for t, c in fill(x, max(start, last * 60)) if start <= t <= now})
          except Exception: return x, None
        elif m - last > 3: return x, None
        P[m] = mids[x]; K = sorted(P); return x, dict(t=[k * 60 for k in K[:-1]] + [int(now)], c=[P[k] for k in K])
    with ThreadPoolExecutor(4) as p:
        for x, v in p.map(one, [x for x in UNI if x in mids]):
            if v: out[x] = v
            elif x in old: keep[x] = old[x]
    return out
def prices():
    now = time.time(); start = int(now // 86400) * 86400; m, c = ask({"type": "metaAndAssetCtxs"}); mids, lev, cost = {}, {}, {}
    for a, x in zip(m["universe"], c):
        if a["name"] in UNI and x.get("midPx") and not a.get("isDelisted"): mids[a["name"]] = float(x["midPx"]); lev[a["name"]] = a["maxLeverage"]; I = x.get("impactPxs"); cost[a["name"]] = max(.00065, .00055 + (.5 * (float(I[1]) / float(I[0]) - 1) if I else .001))  # fee, slippage and the spread of this moment
    def fill(x, since): return [(k["t"] / 1000, float(k["c"])) for k in ask({"type": "candleSnapshot", "req": {"coin": x, "interval": "1m", "startTime": int(since * 1000), "endTime": int(now * 1000)}})]
    try: old = json.loads(F.read_text(encoding="utf-8"))
    except (OSError, ValueError): old = {}
    keep = {}; out = merge(old, mids, start, now, fill, keep); t = F.with_suffix(".tmp"); t.write_text(json.dumps({**keep, **out}), encoding="utf-8"); os.replace(t, F)
    return {x: dict(v, start=start, end=start + 86400, prev=None, lev=lev[x], cost=cost[x]) for x, v in out.items()}
