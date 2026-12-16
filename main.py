#!/usr/bin/env python3
"""Polar Night SOL Hourly Sprint bot (agent-fun/bars-replay/v1, pure stdlib).

Strategy, tuned on the kit dev window (136 hourly bars, 7 symbols) and on
rolling 72-hour sub-windows of it, not on any single spike:

- Start 35% invested, equal weight across the universe, so an early rally is
  not missed while there is too little history to judge the regime.
- Every 12 bars, rotate into concentration only on confirmed strength:
  symbols whose trailing 24-bar log return exceeds +1%, best first, at most
  three of them at 24.5% each (just under the 25% weight cap). When nothing
  confirms, fall back to a 14% equal-weight defensive book instead of
  chasing a falling market at full size -- that is what lets the bot beat
  buy-and-hold in a down window while still participating in an up window.
- Dip overlay, checked every 3 bars: if the equal-weight universe has
  fallen more than 2.2% over the last 6 bars, buy the four most beaten-down
  symbols at 24.5% each and hold for 12 bars (mean reversion after a sharp
  hourly flush), then return to the trend rule, with a 6-bar cooldown
  before another dip entry.
- A 2%-of-equity tolerance band suppresses dust rebalancing trades and
  their fees. Sells are sent first and the matching buys on the next bar,
  because a sell's proceeds never fund a buy in the same reply.
- Slippage is left wide open, as the house baselines do: pool depth in this
  universe makes modelled impact negligible at this size, and a rejected
  rotation costs more than the gap it would protect against.

The bot speaks the line protocol directly (one JSON object per line on
stdin/stdout), so the repository is a single self-contained file with no
vendored code. It is deterministic: no clock, no environment, no randomness.
"""

import json
import math
import sys

INIT_EXPOSURE = 0.35        # equal-weight book before any signal exists
DEFENSIVE_EXPOSURE = 0.14   # equal-weight book when no trend confirms
TREND_LOOKBACK = 24         # bars of log return for the trend rule
TREND_THRESHOLD = 0.01      # a symbol must be up >1% over the lookback
TREND_TOP_N = 3             # concentrated: fewer than half the universe
REBALANCE_EVERY = 12        # bars between trend rotations
DIP_LOOKBACK = 6            # bars for the flush detector
DIP_THRESHOLD = -0.022      # equal-weight 6-bar log return below this
DIP_TOP_N = 4               # most beaten-down symbols bought on a dip
DIP_HOLD = 12               # bars a dip book is held
DIP_COOLDOWN = 6            # bars before another dip entry is allowed
MAX_WEIGHT = 0.245          # just under the 2500 bps cap
BAND_FRACTION = 0.02        # ignore target changes under 2% of equity
MAX_SLIPPAGE_BPS = 10_000


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}          # symbol -> qty (int, at qty_scale)
        self.pending_target = None   # target weights whose buys wait a bar
        self.dip_until = -1
        self.dip_cooldown_until = 0
        self.started = False
        self.order_seq = 0
        self.orders_sent = 0

    # -- state ---------------------------------------------------------
    def apply_batch(self, batch):
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            if sym in self.meta:
                self.latest[sym] = int(bar["c"])
        for sym in self.symbols:
            self.closes[sym].append(self.latest.get(sym))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: int(p["qty"]) for p in account.get("positions", [])
        }

    def value(self, symbol):
        """Current position value in quote units at the latest close."""
        qty = self.positions.get(symbol, 0)
        price = self.latest.get(symbol)
        if qty == 0 or price is None:
            return 0
        meta = self.meta[symbol]
        return (
            qty * price * 10 ** self.quote_scale
            // 10 ** (int(meta["qty_scale"]) + int(meta["price_scale"]))
        )

    def log_return(self, symbol, lookback):
        hist = self.closes[symbol]
        if len(hist) <= lookback:
            return None
        now, then = hist[-1], hist[-1 - lookback]
        if not now or not then:
            return None
        return math.log(now / then)

    def universe_return(self, lookback):
        vals = [self.log_return(s, lookback) for s in self.symbols]
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else None

    # -- target books --------------------------------------------------
    def equal_book(self, exposure):
        priced = [s for s in self.symbols if s in self.latest]
        if not priced:
            return {}
        weight = min(MAX_WEIGHT, exposure / len(priced))
        return {s: weight for s in priced}

    def trend_book(self):
        lookback = min(TREND_LOOKBACK, len(self.closes[self.symbols[0]]) - 1)
        if lookback < 6:
            return None
        scored = []
        for sym in self.symbols:
            ret = self.log_return(sym, lookback)
            if ret is not None and ret > TREND_THRESHOLD:
                scored.append((ret, sym))
        # Best return first; symbol name breaks ties deterministically.
        scored.sort(key=lambda item: (-item[0], item[1]))
        picks = [sym for _, sym in scored[:TREND_TOP_N]]
        if not picks:
            return self.equal_book(DEFENSIVE_EXPOSURE)
        weight = min(MAX_WEIGHT, 0.98 / len(picks))
        return {sym: weight for sym in picks}

    def dip_book(self):
        scored = []
        for sym in self.symbols:
            ret = self.log_return(sym, DIP_LOOKBACK)
            if ret is not None:
                scored.append((ret, sym))
        if not scored:
            return None
        # Most beaten down first; symbol name breaks ties deterministically.
        scored.sort(key=lambda item: (item[0], item[1]))
        picks = [sym for _, sym in scored[:DIP_TOP_N]]
        weight = min(MAX_WEIGHT, 0.98 / len(picks))
        return {sym: weight for sym in picks}

    # -- decision ------------------------------------------------------
    def decide(self, seq):
        """Target weights for this bar, or None to hold the current book."""
        rel = seq - self.warmup
        if rel < 0:
            return None
        if self.pending_target is not None:
            target, self.pending_target = self.pending_target, None
            return target
        if not self.started:
            self.started = True
            # With a warm-up history the regime is already readable; without
            # one, start from the partial equal-weight book.
            if len(self.closes[self.symbols[0]]) > TREND_LOOKBACK:
                book = self.trend_book()
                if book is not None:
                    return book
            return self.equal_book(INIT_EXPOSURE)
        if self.dip_until > rel:
            return None
        force_trend = False
        if self.dip_until == rel:
            self.dip_until = -1
            self.dip_cooldown_until = rel + DIP_COOLDOWN
            force_trend = True
        if (
            rel % 3 == 0
            and rel >= self.dip_cooldown_until
            and len(self.closes[self.symbols[0]]) > DIP_LOOKBACK
        ):
            flush = self.universe_return(DIP_LOOKBACK)
            if flush is not None and flush < DIP_THRESHOLD:
                book = self.dip_book()
                if book:
                    self.dip_until = rel + DIP_HOLD
                    return book
        if force_trend or (rel > 0 and rel % REBALANCE_EVERY == 0):
            return self.trend_book()
        # Guardrail insurance: the minimum bar is 8 trades. The opening book
        # plus scheduled rotations clear it in every backtest, but if fills
        # were refused along the way, force one late rotation rather than
        # finish below the bar and rank under every entry that meets it.
        if rel >= 54 and self.orders_sent < 10 and rel % 3 == 0:
            return self.trend_book() or self.equal_book(DEFENSIVE_EXPOSURE)
        return None

    # -- orders --------------------------------------------------------
    def orders_for(self, target):
        """Turn target weights into orders; stage buys behind sells."""
        band = max(1, int(self.equity * BAND_FRACTION))
        cap_value = int(self.equity * MAX_WEIGHT)
        sells, buys = [], []
        for sym in self.symbols:
            if sym not in self.latest:
                continue
            current = self.value(sym)
            want = min(cap_value, int(self.equity * target.get(sym, 0.0)))
            if current > want + band:
                qty = self.positions.get(sym, 0)
                sell_qty = qty if want == 0 else qty * (current - want) // current
                if sell_qty > 0:
                    sells.append((sym, sell_qty))
            elif want > current + band:
                buys.append((sym, want - current))
        orders = []
        if sells:
            for sym, qty in sells:
                orders.append(self._order("sell", sym, "qty", qty))
            if buys:
                # Proceeds land at the next open and cannot fund these buys
                # in the same reply, so the buys go out on the next bar.
                self.pending_target = target
            return orders
        cash = self.cash
        for sym, amount in buys:
            amount = min(amount, cash)
            if amount > band:
                orders.append(
                    self._order("buy", sym, "notional_quote_units", amount)
                )
                cash -= amount
        return orders

    def _order(self, side, symbol, amount_key, amount):
        self.order_seq += 1
        return {
            "side": side,
            "client_id": "o%d" % self.order_seq,
            "symbol": symbol,
            amount_key: str(int(amount)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            bot.apply_batch(msg)
            target = bot.decide(int(msg["seq"]))
            orders = bot.orders_for(target) if target is not None else []
            bot.orders_sent += len(orders)
            cap = int(bot.hello["caps"]["max_orders_per_bar"])
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders[:cap]}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
