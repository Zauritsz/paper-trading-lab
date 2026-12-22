"""The day trader's skills. Each looks only at one stock's minute prices so far today (and the market's) and answers 1 = buy, -1 = short, 0 = nothing.
Every number a skill uses has fixed limits. The coach may try other numbers inside those limits; it cannot write code or change the money rules in day.py."""
import json, os
import data
F = data.HOME / "brain_skills.json"; MAX_VERSIONS = 4  # per skill, the original included
sg = lambda x: (x > 0) - (x < 0)
def breakout(c, z, p):
    n = int(p["minutes"]); w = c[-n - 1:-1]; return 0 if len(c) < n + 2 else 1 if c[-1] > max(w) * (1 + p["edge"]) else -1 if c[-1] < min(w) * (1 - p["edge"]) else 0
def snap(c, z, p):
    n = int(p["minutes"])
    if len(c) < n + 27: return 0
    M = [c[i] / c[i - n] - 1 for i in range(max(n, len(c) - 61), len(c) - n)]; m = c[-1] / c[-n - 1] - 1; sd = (sum(x * x for x in M) / len(M)) ** .5; return -sg(m) if abs(m) > max(p["times"] * sd, p["move"]) else 0
def pause(c, z, p):
    n = int(p["average"]); d = c[-1] / c[0] - 1; s = sg(d)
    if len(c) < max(32, n + 2): return 0
    a = sum(c[-n - 1:-1]) / n; return s if abs(d) > p["day"] and s * (c[-1] - a) > 0 >= s * (c[-2] - a) else 0
def headline(c, z, p): d = c[-1] / c[0] - 1; t = z.get("tone") or 0; return sg(t) if len(c) >= 32 and t * d > 0 and abs(d) > p["move"] else 0
def opening(c, z, p):
    n = int(p["minutes"])
    if len(c) < n + 3 or len(c) > 240: return 0
    h, l = max(c[:n]), min(c[:n]); return 1 if c[-1] > h >= max(c[n:-1]) else -1 if c[-1] < l <= min(c[n:-1]) else 0
def strength(c, z, p):
    n = int(p["minutes"]); m = z.get("spy") or []
    if min(len(c), len(m)) < n + 2: return 0
    x = c[-1] / c[-n - 1] - m[-1] / m[-n - 1]; return sg(x) if abs(x) > p["lead"] else 0
def laggard(c, z, p):
    n = int(p["minutes"]); m = z.get("spy") or []
    if min(len(c), len(m)) < n + 22: return 0
    d = m[-1] / m[-n - 1] - 1; return sg(d) if abs(d) > p["market"] and sg(d) * (c[-1] / c[-n - 1] - 1) < abs(d) * p["share"] else 0
def squeeze(c, z, p):
    n = int(p["minutes"])
    if len(c) < 3 * n + 2: return 0
    r = lambda w: max(w) / min(w) - 1; w = c[-n - 1:-1]; old = [r(c[i - n:i]) for i in range(n, len(c) - n, n)]; tight = r(w) < p["share"] * sum(old) / len(old); return 0 if not tight else 1 if c[-1] > max(w) * 1.0003 else -1 if c[-1] < min(w) * .9997 else 0
def gap(c, z, p):
    v = z.get("prev")
    if not v or not 15 <= len(c) <= 180: return 0
    g = c[0] / v - 1; s = -sg(g); return s if abs(g) > p["gap"] and s * (c[-1] / c[0] - 1) > p["turn"] else 0
def late(c, z, p): d = c[-1] / c[0] - 1; return sg(d) if (z.get("left") or 999) < p["left"] and abs(d) > p["day"] and len(c) > 40 and sg(d) * (c[-1] / c[-16] - 1) > 0 else 0
# name: (function, what it does, {number: (start value, lowest, highest)})
SKILLS = {
 "breakout": (breakout, "Follows a price that leaves the range of the last half hour", dict(minutes=(30, 10, 120), edge=(.0005, 0, .003))),
 "snap back": (snap, "Bets that a sudden jump or drop is partly taken back", dict(minutes=(5, 2, 20), times=(2.5, 1.5, 5), move=(.004, .002, .015))),
 "trend after a pause": (pause, "Joins the day's direction when it goes on after a rest", dict(day=(.008, .003, .03), average=(20, 8, 60))),
 "news": (headline, "Follows good or bad news when the price agrees", dict(move=(.002, 0, .02))),
 "opening range": (opening, "Follows the first exit from the first half hour's range", dict(minutes=(30, 5, 60))),
 "stronger than the market": (strength, "Follows a stock that clearly beats or trails the market", dict(minutes=(30, 10, 120), lead=(.006, .002, .03))),
 "catching up": (laggard, "Bets that a stock follows after the market has moved", dict(minutes=(10, 5, 60), market=(.002, .001, .01), share=(.25, -.5, .6))),
 "calm before a move": (squeeze, "Follows the break after an unusually quiet spell", dict(minutes=(20, 8, 40), share=(.5, .2, .8))),
 "gap closing": (gap, "Bets that a jump at the opening is filled again", dict(gap=(.01, .004, .05), turn=(.002, .0005, .01))),
 "late trend": (late, "Follows the day's direction near the close", dict(left=(90, 30, 150), day=(.01, .004, .04)))}
def valid(name, p):
    """The numbers if they all belong to this skill and lie inside its limits, else None."""
    if name not in SKILLS or not isinstance(p, dict): return None
    L = SKILLS[name][2]; q = {k: v[0] for k, v in L.items()}
    for k, v in p.items():
        if k not in L or type(v) not in (int, float) or not L[k][1] <= v <= L[k][2]: return None
        q[k] = int(v) if isinstance(L[k][0], int) else round(float(v), 5)
    return q
originals = lambda: [dict(id=n, skill=n, numbers={k: v[0] for k, v in s[2].items()}, by="original") for n, s in SKILLS.items()]
def versions():
    """The originals plus the coach's versions that are still in use. A damaged file means: originals only."""
    try: V = json.loads(F.read_text(encoding="utf-8"))["versions"]; return originals() + [v for v in V if not v.get("retired") and valid(v["skill"], v["numbers"])]
    except (OSError, ValueError, KeyError, TypeError): return originals()
def look(c, z, V=None):
    out = []
    for v in V if V is not None else originals():
        try: d = SKILLS[v["skill"]][0](c, z, v["numbers"])
        except (IndexError, ZeroDivisionError, ValueError): d = 0
        if d: out.append((v["id"], d))
    return out
