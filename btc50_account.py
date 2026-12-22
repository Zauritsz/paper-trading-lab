#!/usr/bin/env python3
"""Paper only: hold Bitcoin while its daily close is above the average of the last 50 closes, otherwise cash. €100, no leverage.
Cost 0.10% per switch plus real funding, as in long_research.py. No key, no orders.

The whole account is recalculated from the start day on every run, so a missed run (PC off) changes nothing.
-> btc50/state.json.   Do not edit N mid-test."""
import json, time, urllib.request
from pathlib import Path

DIR = Path(__file__).resolve().parent / "btc50"
N, COST, START, DAY = 50, .001, 100.0, 86_400_000


def get(path):
    with urllib.request.urlopen("https://fapi.binance.com/fapi/v1/" + path, timeout=30) as r:
        return json.load(r)


def account(days, closes, funding, first, price):
    """days/closes: finished daily bars; first: index of the close where the test began; price: latest price."""
    eq, held, buys, curve = START, 0, 0, []
    for i in range(first, len(closes)):
        if i > first:
            eq *= 1 + held * (closes[i] / closes[i - 1] - 1 - funding.get(days[i], 0))
        want = 1 if closes[i] > sum(closes[i - N + 1:i + 1]) / N else 0
        eq *= 1 - abs(want - held) * COST
        buys += want > held; held = want
        curve.append([days[i], round(eq, 2), round(START * (1 - COST) * closes[i] / closes[first], 2)])
    live = price / closes[-1]
    return dict(equity=round(eq * (1 + held * (live - 1)), 2), hold=round(START * (1 - COST) * price / closes[first], 2),
                in_market=bool(held), buys=buys, price=price, average=round(sum(closes[-N:]) / N, 1), curve=curve[-200:])


def main():
    DIR.mkdir(exist_ok=True)
    now = int(time.time() * 1000)
    bars = get("klines?symbol=BTCUSDT&interval=1d&limit=1000")
    done = [b for b in bars if b[6] < now]
    days, closes = [b[0] // DAY for b in done], [float(b[4]) for b in done]
    f = DIR / "start.json"
    if not f.exists():
        f.write_text(json.dumps({"day": days[-1], "ts": now // 1000}), encoding="utf-8")
    start = json.loads(f.read_text(encoding="utf-8"))
    funding = {}
    for x in get(f"fundingRate?symbol=BTCUSDT&startTime={start['day'] * DAY}&limit=1000"):
        funding[x["fundingTime"] // DAY] = funding.get(x["fundingTime"] // DAY, 0) + float(x["fundingRate"])
    out = account(days, closes, funding, days.index(start["day"]), float(bars[-1][4]))
    out.update(ts=now // 1000, since=start["ts"])
    tmp = DIR / "state.tmp"
    tmp.write_text(json.dumps(out), encoding="utf-8")
    tmp.replace(DIR / "state.json")
    print(f"BTC50 paper: €{out['equity']} (holding BTC: €{out['hold']}) {'in Bitcoin' if out['in_market'] else 'in cash'}, price {out['price']} vs average {out['average']}")


def selftest():
    d = list(range(100, 160)); c = [100.0] * 50 + [110, 121, 90, 90, 90, 90, 90, 90, 90, 90]
    r = account(d, c, {}, 49, 90)
    # flat at 100 = not above: cash; buys at 110, +10% to 121, -25.6% to 90 then sells, two switches
    want = 100 * .999 * 1.1 * (90 / 121) * .999
    assert abs(r["equity"] - round(want, 2)) < .02 and r["buys"] == 1 and not r["in_market"], r
    print("selftest ok")


if __name__ == "__main__":
    import sys
    selftest() if "--selftest" in sys.argv else main()
