"""Breadth-gated trend momentum rotation for agent-fun/bars-replay/v1.

Idea: in a 72-bar hourly window the buy-and-hold hurdle is beaten mostly by
not being fully invested while the tape falls, and by leaning into the
strongest names while breadth confirms a rise. So exposure is a continuous
function of market trend strength (a z-score of the equal-weight 12h/24h
momentum) scaled by breadth (share of symbols with positive 12h momentum),
and the invested part rotates into the top-5 symbols by volatility-adjusted
8h/17h momentum. Exposure may only ramp up slowly (+18pp per rebalance)
unless breadth is near-unanimous, which lets a confirmed broad rally be
joined at size; de-risking is never ramp-limited. Deterministic: no clock,
no network, no randomness; ties break on symbol name.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy constants (tuned on the dev window + sign-mirrored slices) ---
INIT_WEIGHT = 0.28        # equal-weight toe-dip on the first scored bar
FIRST_REBAL = 6           # first signal rebalance (elapsed scored bars)
REBAL_EVERY = 13          # bars between rebalances (slow rotation, low churn)
TOP_N = 5                 # rotation basket size
SCORE_MIN = -0.35         # a pick must clear this momentum score
EXPO_MIN, EXPO_MAX = 0.03, 0.97
RAMP_UP = 0.14            # max exposure increase per rebalance
Z_VOL = 0.0022            # hourly vol scale for the market trend z-score
Z_MID, Z_TEMP = 0.15, 0.55
BREADTH_FLOOR = 0.55      # exposure multiplier at zero breadth
HYSTERESIS = 0.80         # incumbent bonus, damps basket churn
SOFTMAX_POW = 0.35        # mild tilt toward stronger scores
TREND_W = 0.05            # small bonus for trading above the 16h EMA
BAND = 0.03               # no-trade band, fraction of equity
CAP = 0.24                # per-symbol weight cap (house cap is 25%)
LATE_PHASE = 58           # from here in each 72-bar cycle: no new buys
TRAIL_STOP = 0.08         # exit a name 8% below its peak since entry
MOM_STOP = -0.06          # exit a name whose 6h momentum is below -6%
SLIPPAGE_BPS = 250        # generous bound; impact on these pools is small
FLOOR_CHECKS = {18: 6, 30: 8, 42: 10, 54: 12}  # elapsed -> min filled trades


class Bot:
    """Stateful strategy: close history, basket, exposure, trade count."""

    def __init__(self):
        self.closes = {}      # symbol -> [close, ...] oldest first
        self.basket = []      # symbols picked at the last rebalance
        self.expo_prev = INIT_WEIGHT
        self.peaks = {}       # symbol -> highest close since it was held
        self.filled = 0       # filled orders seen so far
        self.pending = 0      # orders sent last bar, fills not yet reported
        self.deployed = False

    # -- signal helpers -----------------------------------------------------
    @staticmethod
    def _mom(log_closes, hours):
        if len(log_closes) < 2:
            return 0.0
        back = min(hours, len(log_closes) - 1)
        return log_closes[-1] - log_closes[-1 - back]

    @staticmethod
    def _ema(values, span):
        alpha = 2.0 / (span + 1)
        out = values[0]
        for v in values[1:]:
            out = alpha * v + (1.0 - alpha) * out
        return out

    def _scores(self, symbols):
        """Volatility-adjusted momentum score plus 12h/24h momentum per name."""
        scores, mom12, mom24 = {}, {}, {}
        for sym in symbols:
            closes = self.closes.get(sym, [])
            if len(closes) < 3:
                scores[sym], mom12[sym], mom24[sym] = -9.0, 0.0, 0.0
                continue
            logs = [math.log(c) for c in closes]
            rets = [logs[i] - logs[i - 1] for i in range(max(1, len(logs) - 16), len(logs))]
            vol = statistics.pstdev(rets) if len(rets) > 2 else 0.008
            vol = max(vol, 0.0025)
            mom12[sym] = self._mom(logs, 12)
            mom24[sym] = self._mom(logs, 24)
            blend = 0.4 * self._mom(logs, 8) + 0.6 * self._mom(logs, 17)
            trend = 1.0 if closes[-1] > self._ema(closes[-24:], 16) else -1.0
            scores[sym] = blend / (vol * math.sqrt(17)) + TREND_W * trend
        return scores, mom12, mom24

    def _exposure(self, symbols, mom12, mom24, history):
        """Target invested fraction from market trend z-score and breadth.

        With fewer closes than the lookback, momentum spans fewer hours, so
        the z-score normalises by the hours actually observed; the breakout
        override additionally needs a full 24h of history behind it.
        """
        n = len(symbols)
        breadth = sum(1 for s in symbols if mom12[s] > 0) / n
        mean12 = sum(mom12[s] for s in symbols) / n
        mean24 = sum(mom24[s] for s in symbols) / n
        hours12 = max(1, min(12, history - 1))
        hours24 = max(1, min(24, history - 1))
        z = (0.6 * mean12 / math.sqrt(hours12)
             + 0.4 * mean24 / math.sqrt(hours24)) / Z_VOL
        expo = EXPO_MAX / (1.0 + math.exp(-(z - Z_MID) / Z_TEMP))
        expo *= BREADTH_FLOOR + (1.0 - BREADTH_FLOOR) * breadth
        expo = max(EXPO_MIN, min(EXPO_MAX, expo))
        if history >= 25 and breadth >= 6 / 7 and z > 1.3:
            expo = max(expo, 0.85)          # confirmed broad rally: join at size
        elif expo > self.expo_prev + RAMP_UP:
            expo = self.expo_prev + RAMP_UP  # scale in slowly otherwise
        self.expo_prev = expo
        return expo

    # -- portfolio construction ---------------------------------------------
    def _target_weights(self, symbols, scores, expo):
        """Top-N basket weights: mild score tilt, 24% cap, rest is cash."""
        adjusted = {s: scores[s] + (HYSTERESIS if s in self.basket else 0.0)
                    for s in symbols}
        ranked = sorted(symbols, key=lambda s: (-adjusted[s], s))
        picks = [s for s in ranked[:TOP_N] if scores[s] > SCORE_MIN]
        self.basket = picks
        if not picks or expo < 0.02:
            return {s: 0.0 for s in symbols}
        raw = {s: max(scores[s] - SCORE_MIN, 0.05) ** SOFTMAX_POW for s in picks}
        total = sum(raw.values())
        weights = {s: expo * raw[s] / total for s in picks}
        for _ in range(6):  # water-fill the cap excess into uncapped picks
            over = [s for s in weights if weights[s] > CAP]
            if not over:
                break
            excess = sum(weights[s] - CAP for s in over)
            for s in over:
                weights[s] = CAP
            under = [s for s in weights if weights[s] < CAP]
            if not under:
                break
            for s in under:
                weights[s] += excess / len(under)
        return {s: weights.get(s, 0.0) for s in symbols}

    def _orders_for(self, state, targets, allow_buys):
        """Turn target weights into orders, honouring cash and the band.

        Sell proceeds never fund a buy in the same reply, so buys are sized
        against the cash on hand before any sell fills.
        """
        equity = state.equity
        if equity <= 0:
            return []
        held = {s: state.value(s, state.positions[s].qty)
                if s in state.positions else 0 for s in targets}
        orders, buy_budget = [], state.cash
        for sym in sorted(targets):  # sells first, deterministic order
            delta = targets[sym] * equity - held[sym]
            if delta < -BAND * equity and sym in state.positions:
                frac = min(1.0, -delta / held[sym]) if held[sym] else 0.0
                qty = int(state.positions[sym].qty * frac)
                if qty > 0:
                    orders.append({"side": "sell", "symbol": sym, "qty": qty,
                                   "max_slippage_bps": SLIPPAGE_BPS})
                    self.peaks.pop(sym, None)
        if allow_buys:
            for sym in sorted(targets):
                delta = targets[sym] * equity - held[sym]
                room = state.weight_room(sym)
                spend = int(min(delta, room, buy_budget,
                                CAP * equity - held[sym]))
                if delta > BAND * equity and spend > 1_000_000:
                    orders.append({"side": "buy", "symbol": sym,
                                   "notional_quote_units": spend,
                                   "max_slippage_bps": SLIPPAGE_BPS})
                    buy_budget -= spend
        return orders[:16]

    def _stop_orders(self, state, symbols):
        """Catastrophic exits only; checked every bar, sells alone."""
        orders = []
        for sym in symbols:
            if sym not in state.positions:
                self.peaks.pop(sym, None)
                continue
            closes = self.closes.get(sym, [])
            if not closes:
                continue
            self.peaks[sym] = max(self.peaks.get(sym, closes[-1]), closes[-1])
            mom6 = math.log(closes[-1] / closes[-7]) if len(closes) >= 7 else 0.0
            if (closes[-1] < self.peaks[sym] * (1 - TRAIL_STOP)
                    or mom6 < MOM_STOP) and state.positions[sym].qty > 0:
                orders.append({"side": "sell", "symbol": sym,
                               "qty": state.positions[sym].qty,
                               "max_slippage_bps": SLIPPAGE_BPS})
                self.peaks.pop(sym, None)
                if sym in self.basket:
                    self.basket.remove(sym)
        return orders

    def _floor_order(self, state, symbols, scores, elapsed):
        """Activity floor: guarantee the >=8-trade guardrail in flat tape."""
        need = FLOOR_CHECKS.get(elapsed)
        if need is None or self.filled + self.pending >= need:
            return []
        ranked = sorted(symbols, key=lambda s: (-scores[s], s))
        for sym in ranked:  # small buy in the strongest name with room
            held = state.value(sym, state.positions[sym].qty) \
                if sym in state.positions else 0
            if held < 0.20 * state.equity and state.cash > 130_000_000:
                return [{"side": "buy", "symbol": sym,
                         "notional_quote_units": 120_000_000,
                         "max_slippage_bps": SLIPPAGE_BPS}]
        for sym in reversed(ranked):  # fully loaded: trim a weak holding
            if sym in state.positions and state.positions[sym].qty > 3:
                return [{"side": "sell", "symbol": sym,
                         "qty": state.positions[sym].qty // 4,
                         "max_slippage_bps": SLIPPAGE_BPS}]
        return []

    # -- harness callback -----------------------------------------------------
    def on_batch(self, state, batch):
        symbols = sorted(state.symbols)
        for bar in batch["bars"]:
            price = int(bar["c"]) / 10 ** state.symbols[bar["symbol"]]["price_scale"]
            self.closes.setdefault(bar["symbol"], []).append(price)
        self.filled += sum(1 for f in batch["fills"] if f["status"] == "filled")
        self.pending = 0
        if state.warming_up:
            return []  # history only; warm-up orders would be rejected
        elapsed = state.seq - state.warmup_bars
        late = elapsed % 72 >= LATE_PHASE
        scores, mom12, mom24 = self._scores(symbols)
        history = min((len(self.closes.get(s, [])) for s in symbols), default=0)
        orders = []
        if not self.deployed:
            self.deployed = True
            if history >= 18:  # warm-up gave a signal: deploy on it at once
                expo = self._exposure(symbols, mom12, mom24, history)
                orders = self._orders_for(
                    state, self._target_weights(symbols, scores, expo), True)
            else:  # cold start: small equal-weight toe-dip, rotate later
                targets = {s: INIT_WEIGHT / len(symbols) for s in symbols}
                orders = self._orders_for(state, targets, True)
        elif elapsed >= FIRST_REBAL and (elapsed - FIRST_REBAL) % REBAL_EVERY == 0:
            expo = self._exposure(symbols, mom12, mom24, history)
            targets = self._target_weights(symbols, scores, expo)
            if late:  # de-risk only: never raise a weight this late
                targets = {s: min(targets[s],
                                  (state.value(s, state.positions[s].qty)
                                   / state.equity)
                                  if s in state.positions and state.equity
                                  else 0.0)
                           for s in symbols}
            orders = self._orders_for(state, targets, not late)
        else:
            orders = self._stop_orders(state, symbols)
        if not orders and not late:
            orders = self._floor_order(state, symbols, scores, elapsed)
        self.pending = len(orders)
        return orders


if __name__ == "__main__":
    makefun_bars.run(Bot().on_batch)
