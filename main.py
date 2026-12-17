"""Polar Night SOL Hourly Sprint entry: momentum rotation with drawdown control.

Paper trading only. The bot keeps an hourly close history for every symbol of the universe,
ranks the symbols by a blend of their 6, 12 and 24 hour returns with a penalty for realized
volatility, and holds the strongest few of them that still have positive momentum, each at a
fixed share of equity. A holding leaves when its momentum turns negative, when it is well
under water, or when the ranking moves on at a scheduled rebalance. When nothing clears the
momentum bar the book sits in cash, with one small probe position while the best name turns up.
It also stands aside entirely while the whole board is falling, since a rotation into the least
bad name still pays fees for a loss when every name is going down.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars  # noqa: E402

# Ranking. Each horizon weights its own return, and the blend pays a penalty for the realized
# volatility of the last day, so a jumpy symbol needs a stronger trend to earn a slot.
HORIZONS = ((6, 3.0), (12, 3.0), (24, 4.0))
VOL_WINDOW = 24
VOL_PENALTY = 0.7
MIN_HISTORY = 7
HOLD_BONUS = 1.0

# Portfolio. How many symbols the book holds, the share of equity each one gets, and how often
# the ranking may move it.
TOP_N = 3
REGIME_BARS = 6
REGIME_MIN = 0.0
TARGET_WEIGHT_BPS = 1900
BREADTH_WEIGHT_BPS = 2200
BREADTH_MIN = 5
REBALANCE_EVERY = 6
DRIFT_BPS = 300
STOP_LOSS_BPS = 700
EXIT_BLEND = -0.002

# Risk. A book that has given back this much from its peak holds one name at the low end of the
# weight range until it recovers.
SOFT_DRAWDOWN_BPS = 1200
SOFT_TOP_N = 1
SOFT_WEIGHT_BPS = 1500
PROBE_BPS = 1000

# Orders. The slippage caps survive a gap at the next open, and the impact cap keeps one order
# small against the pool depth the state exposes.
BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 700
IMPACT_CAP_BPS = 60
BPS = 10_000


def _stdev(values):
    n = len(values)
    if n < 2:
        return None
    mean = sum(values) / n
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))


class Rotation:
    """The strategy: close history, ranking, and the orders it sends for one bar."""

    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.closes = {sym: [] for sym in self.symbols}
        self.last_bar_t = {}
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.peak_equity = None
        self.last_rebalance = None

    # ---------------------------------------------------------------- history

    def _absorb(self, batch):
        """Fold the batch's bars into the close history, ignoring a repeated bar."""
        for bar in batch["bars"]:
            sym = bar["symbol"]
            hist = self.closes.get(sym)
            if hist is None:
                continue
            if bar["t"] <= self.last_bar_t.get(sym, -1):
                continue
            self.last_bar_t[sym] = bar["t"]
            hist.append(int(bar["c"]))
            if len(hist) > 256:
                del hist[:-256]

    def _fresh(self, sym, batch):
        """True when the symbol printed a bar on this batch, so a fill at the next open can land."""
        t = self.last_bar_t.get(sym)
        return t is not None and abs(batch["t"] - t) <= 3_600_000

    def _short_up(self, sym):
        closes = self.closes[sym]
        return len(closes) >= 7 and closes[-7] > 0 and closes[-1] > closes[-7]

    # ---------------------------------------------------------------- ranking

    def _blend(self, closes):
        """The blended return over every horizon the history covers so far, renormalized."""
        last = closes[-1]
        if last <= 0:
            return None
        total = 0.0
        weight = 0.0
        for back, w in HORIZONS:
            if len(closes) <= back:
                continue
            base = closes[-1 - back]
            if base <= 0:
                return None
            total += w * (last / base - 1.0)
            weight += w
        return None if weight <= 0.0 else total / weight

    def _regime(self):
        """The average return over the last few hours across the symbols with the history for it.

        One weak name is a rotation candidate; the whole board drifting down is not, and a book
        that keeps buying into a falling board pays fees for nothing. None while too little is known.
        """
        total = 0.0
        count = 0
        for sym in self.symbols:
            closes = self.closes[sym]
            if len(closes) <= REGIME_BARS:
                continue
            base = closes[-1 - REGIME_BARS]
            if base <= 0:
                continue
            total += closes[-1] / base - 1.0
            count += 1
        return None if count == 0 else total / count

    def _vol(self, closes):
        """Per bar standard deviation of the last day of returns, or None with too little history."""
        span = min(VOL_WINDOW, len(closes) - 1)
        if span < 6:
            return None
        rets = []
        for i in range(len(closes) - span, len(closes)):
            prev = closes[i - 1]
            if prev <= 0:
                return None
            rets.append(closes[i] / prev - 1.0)
        return _stdev(rets)

    def rank(self):
        """(score, blend, symbol) for every symbol with enough history, best score first."""
        rows = []
        for sym in self.symbols:
            closes = self.closes[sym]
            if len(closes) < MIN_HISTORY:
                continue
            blend = self._blend(closes)
            vol = self._vol(closes)
            if blend is None or vol is None:
                continue
            span = min(VOL_WINDOW, len(closes) - 1)
            rows.append((blend - VOL_PENALTY * vol * math.sqrt(span), blend, sym))
        rows.sort(key=lambda r: (-r[0], r[2]))
        return rows

    # ---------------------------------------------------------------- sizing

    def _weight_bps(self, rows, defensive):
        if defensive:
            return SOFT_WEIGHT_BPS
        positive = sum(1 for score, blend, _sym in rows if score > 0.0 and blend > 0.0)
        return BREADTH_WEIGHT_BPS if positive >= BREADTH_MIN else TARGET_WEIGHT_BPS

    def _buy(self, state, sym, want, cash_left, orders):
        """Queue a buy of at most want, shrinking it until its impact fits the cap."""
        if want <= 0:
            return cash_left
        amount = min(want, state.weight_room(sym), cash_left)
        while amount >= self.min_notional and state.impact_bps(sym, amount) > IMPACT_CAP_BPS:
            amount = amount * 3 // 4
        if amount < self.min_notional or amount > cash_left:
            return cash_left
        orders.append(
            {
                "side": "buy",
                "symbol": sym,
                "notional_quote_units": amount,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        )
        return cash_left - amount

    @staticmethod
    def _sell(sym, holding, orders):
        orders.append(
            {
                "side": "sell",
                "symbol": sym,
                "qty": holding.qty,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            }
        )

    # ---------------------------------------------------------------- decisions

    def on_batch(self, state, batch):
        self._absorb(batch)
        if state.warming_up or state.equity <= 0:
            return []

        equity = state.equity
        self.peak_equity = equity if self.peak_equity is None else max(self.peak_equity, equity)
        defensive = (self.peak_equity - equity) * BPS >= self.peak_equity * SOFT_DRAWDOWN_BPS

        rows = self.rank()
        if not rows:
            return []
        blend_of = {sym: blend for _score, blend, sym in rows}
        held = state.positions
        orders = []

        # Protective exits happen on any bar: momentum gone, or the position under water.
        exiting = set()
        for sym in sorted(held):
            holding = held[sym]
            if holding.qty <= 0:
                continue
            blend = blend_of.get(sym)
            cost = holding.cost
            under_water = cost > 0 and (cost - state.value(sym, holding.qty)) * BPS >= cost * STOP_LOSS_BPS
            if blend is None or blend < EXIT_BLEND or under_water:
                exiting.add(sym)
                self._sell(sym, holding, orders)

        # The target book: positive momentum names that printed a bar on this batch. A name
        # already held keeps its slot when it sits one rank behind a newcomer, so a small rank
        # swap alone does not pay two fees.
        top_n = SOFT_TOP_N if defensive else TOP_N
        regime = self._regime()
        board_up = regime is None or regime >= REGIME_MIN
        candidates = []
        for i, (score, blend, sym) in enumerate(rows if board_up else ()):
            if score <= 0.0 or blend <= 0.0 or sym in exiting or not self._fresh(sym, batch):
                continue
            holding = held.get(sym)
            is_held = holding is not None and holding.qty > 0
            candidates.append((i - (HOLD_BONUS if is_held else 0.0), i, sym))
        candidates.sort()
        target = [sym for _key, _i, sym in candidates[:top_n]]

        due = self.last_rebalance is None or state.seq - self.last_rebalance >= REBALANCE_EVERY
        weight_bps = min(self._weight_bps(rows, defensive), self.max_weight_bps)
        if not target and rows and board_up and not defensive and self._fresh(rows[0][2], batch) and self._short_up(rows[0][2]):
            # Nothing clears the momentum bar: hold one small probe while the best name turns up.
            target = [rows[0][2]]
            weight_bps = PROBE_BPS
        target_value = equity * weight_bps // BPS

        if due:
            # Rotation: sell what left the target book.
            for sym in sorted(held):
                if sym in target or sym in exiting or held[sym].qty <= 0:
                    continue
                self._sell(sym, held[sym], orders)
            self.last_rebalance = state.seq

        # Buys fill the target book from the cash on hand, best rank first. A sale's proceeds do
        # not fund a buy of the same reply, so only cash already held is spent.
        cash_left = state.cash
        for sym in target:
            holding = held.get(sym)
            if holding is None or holding.qty <= 0:
                if due:
                    cash_left = self._buy(state, sym, target_value, cash_left, orders)
                continue
            if not due:
                continue
            gap = target_value - state.value(sym, holding.qty)
            if gap * BPS < equity * DRIFT_BPS:
                continue
            cash_left = self._buy(state, sym, gap, cash_left, orders)

        return orders


def main():
    bot = None

    def on_hello(state):
        nonlocal bot
        bot = Rotation(state.hello)

    makefun_bars.run(lambda state, batch: bot.on_batch(state, batch), on_hello=on_hello)


if __name__ == "__main__":
    main()
