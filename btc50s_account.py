#!/usr/bin/env python3
"""Paper only: the Bitcoin 50-day rule, with the amount sized by how wildly Bitcoin moves. Same rule, start money and costs as btc50_account.py, next to it, never instead of it.
Invested = 40% / (yearly swing of the last 30 days), at most 100%; changes under 5 points are skipped. Nine years of back-test: worst drop -34% instead of -44% (2018-21) and -42% instead of -52% (2022-26), better return for the risk in both, and at all 20 nearby settings (slow_research.py).
The whole account is recalculated from the start day on every run, so a missed run changes nothing.   -> btc50s/state.json"""
import json, math, sys, time
from pathlib import Path
import btc50_account as b
DIR = Path(__file__).resolve().parent / "btc50s"; N, COST, TARGET, STEP, START, DAY = b.N, b.COST, .40, .05, 100.0, b.DAY
def want(c, i, held):
    if c[i] <= sum(c[i - N + 1:i + 1]) / N: return 0.0
    r = [math.log(c[k] / c[k - 1]) for k in range(i - 29, i + 1)]; m = sum(r) / 30; v = (sum((x - m) ** 2 for x in r) / 30 * 365) ** .5; w = min(1.0, TARGET / max(v, 1e-9)); return held if abs(w - held) < STEP else w
def account(days, closes, funding, first, price):
    eq, held, curve = START, 0.0, []
    for i in range(first, len(closes)):
        if i > first: g = closes[i] / closes[i - 1] - 1; r = held * (g - funding.get(days[i], 0)); eq *= 1 + r; held = held * (1 + g) / (1 + r)
        w = want(closes, i, held); eq *= 1 - abs(w - held) * COST; held = w; curve.append([days[i], round(eq, 2)])
    return dict(equity=round(eq * (1 + held * (price / closes[-1] - 1)), 2), invested_pct=round(100 * held), price=price, average=round(sum(closes[-N:]) / N, 1), curve=curve[-200:])
def main():
    DIR.mkdir(exist_ok=True); now = int(time.time() * 1000); bars = b.get("klines?symbol=BTCUSDT&interval=1d&limit=1000"); done = [x for x in bars if x[6] < now]; days, closes = [x[0] // DAY for x in done], [float(x[4]) for x in done]; f = DIR / "start.json"
    if not f.exists(): f.write_text(json.dumps({"day": days[-1], "ts": now // 1000}))
    s = json.loads(f.read_text()); F = {}
    for x in b.get(f"fundingRate?symbol=BTCUSDT&startTime={s['day'] * DAY}&limit=1000"): F[x["fundingTime"] // DAY] = F.get(x["fundingTime"] // DAY, 0) + float(x["fundingRate"])
    o = account(days, closes, F, days.index(s["day"]), float(bars[-1][4])); o.update(ts=now // 1000, since=s["ts"]); t = DIR / "state.tmp"; t.write_text(json.dumps(o)); t.replace(DIR / "state.json"); print(f"BTC50 sized: €{o['equity']}, {o['invested_pct']}% in Bitcoin")
def selftest():
    d = list(range(100, 170)); c = [100.0 * (1.01 if i % 2 else 1) for i in range(60)] + [120, 126] + [90.0] * 8; r = account(d, c, {}, 55, 90.0); assert r["invested_pct"] == 0 and r["equity"] < 100
    w = want(c, 60, 0.0); assert 0 < w <= 1 and want(c, 60, w + .03) == w + .03 and want(c, 63, .5) == 0; calm = [100 + i * .1 for i in range(70)]; assert want(calm, 69, 0) == 1.0
    x = account(d[:62], c[:62], {}, 60, 126.0); w1 = want(c, 60, 0); e1 = 100 * (1 - w1 * COST) * (1 + w1 * .05); h = w1 * 1.05 / (1 + w1 * .05); w2 = want(c, 61, h); assert abs(x["equity"] - e1 * (1 - abs(w2 - h) * COST)) < .01, x; print("selftest ok")
if __name__ == "__main__": selftest() if "--selftest" in sys.argv else main()
