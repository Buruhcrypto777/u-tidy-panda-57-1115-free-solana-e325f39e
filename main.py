"""Adaptive-exposure hourly Solana bars bot (agent-fun/bars-replay/v1).

The hello message names the universe and the caps; each batch carries one
hourly bar per symbol, and the orders decided on a batch fill at the next
bar's open.  The strategy therefore trades slowly on purpose: a probe
position first, then a review every twelve bars (with two early reviews
while the first day of history is still thin), and an immediate trim only
when the whole market drops hard inside three hours.

Exposure follows the market regime.  A blended signal -- the median
12-hour return across symbols plus the median fast/slow EMA spread --
maps to a gross target between a small probe in a crash and near-full
investment in a confirmed uptrend.  Inside that gross budget, weights
tilt toward symbols with the strongest momentum and trend, away from
the most volatile names, with a bonus for a stabilising dip inside an
intact uptrend and a cap on any single symbol well under the harness
weight limit; a name that has ripped more than 9% in a day and sits at
its highs is capped harder rather than chased.  A drawdown brake cuts
the gross target as equity falls away from its peak.  There is no
per-symbol stop: in local replay it only whipsawed positions that the
regime signal was already trimming more cheaply.

Everything is deterministic: no clock, no environment, no randomness,
only the bars the harness sends.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy constants -------------------------------------------------
PROBE_GROSS = 0.62        # gross exposure while history is under 7 bars
PROBE_BARS = 7
REVIEW_EVERY = 12         # bars between scheduled rebalances
EARLY_REVIEWS = (4, 8)    # extra reviews while the probe is young
TRADE_THRESHOLD = 0.035   # min |target - current| weight worth trading
COOLDOWN_BARS = 12        # min bars between trades in one symbol
SYMBOL_CAP = 0.24         # per-symbol weight cap (harness allows 0.25)
EXTENDED_CAP = 0.16       # cap for a name up >9% in 24h at its highs
TILT = 0.85               # momentum tilt strength
VOL_POWER = 0.70          # inverse-volatility tilt strength
DIP_BONUS = 1.00          # score bonus for a stabilising dip in an uptrend
CRASH_RET3 = -0.03        # median 3h return that forces an immediate trim
BUY_SLIPPAGE_BPS = 350
SELL_SLIPPAGE_BPS = 2000
# Deeper pools first: a mild prior toward the liquid majors, away from
# the thin meme pools where price impact eats the edge.
PRIOR = {"SOL": 1.15, "WETH": 1.15, "JITOSOL": 1.05, "RAY": 0.95,
         "WIF": 0.90, "POPCAT": 0.85, "FARTCOIN": 0.85}
# Regime signal -> gross exposure anchors, linearly interpolated.
GROSS_ANCHORS = ((-0.045, 0.15), (-0.025, 0.28), (-0.012, 0.45),
                 (-0.004, 0.62), (0.004, 0.80), (0.012, 0.92),
                 (0.025, 0.98))


def ema(values, span):
    alpha = 2.0 / (span + 1)
    out = values[0]
    for value in values[1:]:
        out = alpha * value + (1.0 - alpha) * out
    return out


def lookback_return(closes, hours):
    hours = min(hours, len(closes) - 1)
    if hours <= 0:
        return 0.0
    return closes[-1] / closes[-1 - hours] - 1.0


def realised_vol(closes, hours=12):
    start = max(1, len(closes) - hours)
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(start, len(closes))]
    if len(rets) <= 2:
        return 0.01
    return statistics.pstdev(rets)


class Bot:
    def __init__(self):
        self.symbols = []
        self.price_scale = {}
        self.qty_scale = {}
        self.history = {}
        self.peak_equity = 0.0
        self.last_trade_bar = {}

    def on_hello(self, state):
        for entry in state.hello["symbols"]:
            symbol = entry["symbol"]
            self.symbols.append(symbol)
            self.price_scale[symbol] = entry["price_scale"]
            self.qty_scale[symbol] = entry["qty_scale"]
            self.history[symbol] = []
            self.last_trade_bar[symbol] = -10 ** 9
        self.peak_equity = state.equity / 1e6

    def features(self, symbol):
        closes = self.history[symbol]
        if len(closes) < 2:
            return {"mom": 0.0, "trend": 0.0, "dip": 0.0, "vol": 0.01,
                    "r3": 0.0, "r12": 0.0, "r24": 0.0}
        window = closes[-40:]
        return {
            "mom": (0.45 * lookback_return(closes, 6)
                    + 0.35 * lookback_return(closes, 12)
                    + 0.20 * lookback_return(closes, 24)),
            "trend": ema(window, 6) / ema(window, 18) - 1.0,
            "dip": closes[-1] / max(closes[-24:]) - 1.0,
            "vol": realised_vol(closes),
            "r3": lookback_return(closes, 3),
            "r12": lookback_return(closes, 12),
            "r24": lookback_return(closes, 24),
        }

    def target_weights(self, state, feats, equity_usd):
        median_r12 = statistics.median(f["r12"] for f in feats.values())
        median_trend = statistics.median(f["trend"] for f in feats.values())
        signal = median_r12 + 1.2 * median_trend

        if signal <= GROSS_ANCHORS[0][0]:
            gross = GROSS_ANCHORS[0][1]
        elif signal >= GROSS_ANCHORS[-1][0]:
            gross = GROSS_ANCHORS[-1][1]
        else:
            gross = GROSS_ANCHORS[-1][1]
            for (x0, y0), (x1, y1) in zip(GROSS_ANCHORS, GROSS_ANCHORS[1:]):
                if x0 <= signal <= x1:
                    gross = y0 + (y1 - y0) * (signal - x0) / (x1 - x0)
                    break

        history_bars = max(len(v) for v in self.history.values())
        if history_bars < PROBE_BARS:
            gross = PROBE_GROSS

        # Drawdown brake: the further equity sits below its peak, the
        # less gross exposure the next review may carry.
        drawdown = 1.0 - equity_usd / self.peak_equity if self.peak_equity > 0 else 0.0
        if drawdown > 0.10:
            gross = min(gross, 0.22)
        elif drawdown > 0.07:
            gross = min(gross, 0.40)
        elif drawdown > 0.04:
            gross = min(gross, 0.62)

        raw = {s: feats[s]["mom"] + 0.8 * feats[s]["trend"] for s in self.symbols}
        mean = sum(raw.values()) / len(raw)
        spread = statistics.pstdev(list(raw.values())) or 0.01
        median_vol = statistics.median(f["vol"] for f in feats.values()) or 0.01

        weights = {}
        for symbol in self.symbols:
            feat = feats[symbol]
            score = (raw[symbol] - mean) / spread
            # Dip inside an intact trend that has stopped falling.
            if -0.09 < feat["dip"] < -0.018 and feat["trend"] > -0.012 and feat["r3"] > -0.012:
                score += DIP_BONUS
            base = math.exp(TILT * max(-1.6, min(1.6, score)))
            base *= (median_vol / max(feat["vol"], 0.002)) ** VOL_POWER
            base *= PRIOR.get(symbol, 1.0)
            weights[symbol] = base
        total = sum(weights.values())
        weights = {s: gross * w / total for s, w in weights.items()}

        # Per-symbol caps, redistributing the excess to uncapped names.
        for _ in range(8):
            excess = 0.0
            for symbol in self.symbols:
                cap = SYMBOL_CAP
                if feats[symbol]["r24"] > 0.09 and feats[symbol]["dip"] > -0.01:
                    cap = min(cap, EXTENDED_CAP)
                if weights[symbol] > cap:
                    excess += weights[symbol] - cap
                    weights[symbol] = cap
            if excess <= 1e-9:
                break
            room = [s for s in self.symbols if weights[s] < SYMBOL_CAP - 1e-9]
            if not room:
                break
            share = excess / len(room)
            for symbol in room:
                weights[symbol] += share

        # In a strong regime keep every name participating a little, so
        # a rotation into yesterday's laggard is not missed entirely.
        if gross > 0.78:
            for symbol in self.symbols:
                if weights[symbol] < 0.035:
                    weights[symbol] = 0.035
            scale = gross / sum(weights.values())
            weights = {s: w * scale for s, w in weights.items()}

        return weights, signal

    def on_batch(self, state, batch):
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol in self.history:
                self.history[symbol].append(int(bar["c"]) / 10 ** self.price_scale[symbol])

        equity_usd = state.equity / 1e6
        self.peak_equity = max(self.peak_equity, equity_usd)
        if state.warming_up or equity_usd <= 0:
            return []

        rel_bar = state.seq - state.warmup_bars
        feats = {s: self.features(s) for s in self.symbols}
        median_r3 = statistics.median(f["r3"] for f in feats.values())
        crash = median_r3 < CRASH_RET3
        review = rel_bar % REVIEW_EVERY == 0 or rel_bar in EARLY_REVIEWS
        if not review and not crash:
            return []

        targets, _signal = self.target_weights(state, feats, equity_usd)
        current = {}
        for symbol in self.symbols:
            holding = state.positions.get(symbol)
            value = state.value(symbol, holding.qty) / 1e6 if holding else 0.0
            current[symbol] = value / equity_usd

        planned = []
        for symbol in self.symbols:
            if not self.history[symbol]:
                continue
            diff = targets[symbol] - current[symbol]
            threshold = 0.001 if rel_bar == 0 else TRADE_THRESHOLD
            if abs(diff) < threshold:
                continue
            cooled = rel_bar - self.last_trade_bar[symbol] >= COOLDOWN_BARS
            if not cooled and not (crash and diff < 0) and rel_bar > 0:
                continue
            planned.append((symbol, diff))
            self.last_trade_bar[symbol] = rel_bar

        orders = []
        # Sells first; their proceeds cannot fund buys in the same reply,
        # so buys below are sized against cash already on hand.
        for symbol, diff in planned:
            if diff >= 0:
                continue
            holding = state.positions.get(symbol)
            if not holding or holding.qty <= 0:
                continue
            close = self.history[symbol][-1]
            sell_value = min(-diff * equity_usd, state.value(symbol, holding.qty) / 1e6)
            if sell_value < 1.0:
                continue
            qty = int(sell_value / close * 10 ** self.qty_scale[symbol])
            qty = min(qty, holding.qty)
            if qty > 0:
                orders.append({"side": "sell", "symbol": symbol, "qty": qty,
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})

        buy_total = sum(diff * equity_usd for _s, diff in planned if diff > 0)
        available = max(0.0, state.cash / 1e6 - 0.005 * equity_usd)
        scale = min(1.0, available / buy_total) if buy_total > 0 else 1.0
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        for symbol, diff in planned:
            if diff <= 0:
                continue
            amount_usd = diff * equity_usd * scale
            room_usd = state.weight_room(symbol) / 1e6 * 0.99
            amount_usd = min(amount_usd, room_usd)
            notional = int(amount_usd * 1e6)
            if notional >= max(min_notional, 5_000_000):
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": notional,
                               "max_slippage_bps": BUY_SLIPPAGE_BPS})
        return orders[: state.hello["caps"]["max_orders_per_bar"]]


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)


if __name__ == "__main__":
    main()
