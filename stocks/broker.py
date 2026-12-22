"""Order sending. Only the paper broker exists. A real broker would be another class with the same two methods, and nothing else would change.
That step needs the owner: a broker account, own keys, a decision about real money. This file refuses anything but paper."""
class PaperBroker:
    MODE = "paper"; SLIP = .0005  # half the spread plus slippage on large US stocks
    def buy(self, sym, money, quote): p = quote * (1 + self.SLIP); return {"qty": money / p, "price": p}
    def sell(self, sym, qty, quote): p = quote * (1 - self.SLIP); return {"qty": qty, "price": p}
def connect(mode="paper"):
    if mode != "paper": raise SystemExit("Only paper trading is built. Real orders need a broker account and the owner's decision.")
    return PaperBroker()
