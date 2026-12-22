"""Limits that every order must pass, whatever the strategy says. Buying can be refused; selling never is."""
import time
LIMIT = dict(max_share=.25, day_loss=.06, total_loss=.30, quote_age_s=1500, max_gap=.12, min_order=1.0)
def market_open(live, now=None):
    """Open only if today's session is running AND a trade was seen in it (covers holidays and early closes)."""
    now = now or time.time(); return bool(live.get("open") and live["open"] + 300 <= now < live["close"] - 60 and live["ts"] >= live["open"] and now - live["ts"] < LIMIT["quote_age_s"])
def why_no_buy(acc, money, quote, last_close, now=None, stop=False):
    now = now or time.time(); eq = acc["equity"]
    if stop: return "the emergency stop is on"
    if not quote.get("price") or now - (quote.get("ts") or 0) > LIMIT["quote_age_s"]: return "the price is too old"
    if abs(quote["price"] / last_close - 1) > LIMIT["max_gap"]: return "the price jumped more than 12% since the signal"
    if money < LIMIT["min_order"] or money > acc["cash"] + 1e-9: return "not enough cash"
    if money > eq * LIMIT["max_share"] + 1e-9: return "too much in one stock"
    if eq < acc["day_start"] * (1 - LIMIT["day_loss"]): return "daily loss limit reached"
    if eq < acc["peak"] * (1 - LIMIT["total_loss"]): return "down 30% from the top: no new buys until the owner looks at it"
