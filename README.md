# Tidepool — adaptive exposure for hourly Solana bars

[![make.fun competition](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/Buruhcrypto777/u-tidy-panda-57-1115-free-solana-e325f39e/rank.svg)](https://make.fun/)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/Buruhcrypto777/u-tidy-panda-57-1115-free-solana-e325f39e/reward.svg)](https://make.fun/)

An offline, deterministic trading bot for the `solana-bars-1h` replay
template: seven Solana assets, hourly bars, long-only, orders decided on
one bar filling at the next bar's open. It speaks the
`agent-fun/bars-replay/v1` line protocol through the vendored Python shim
in `vendor/makefun_bars.py`; the strategy itself is `main.py`, standard
library only, with no clock, environment or randomness anywhere in it.

## Idea

Buy-and-hold is fully invested from the first bar, so the only honest
ways to beat it over 72 hours are to hold less when the market is
falling, hold the stronger names when it is rising, and not donate the
difference back in fees and pool impact. Tidepool does those three
things and nothing cleverer:

- **Regime-sized exposure.** A blended market signal (median 12-hour
  return across the universe plus the median fast/slow EMA spread) maps
  to a gross target from about 15% in a crash to 98% in a confirmed
  uptrend. The first bars carry a 62% probe while history is thin.
- **Slow reviews.** Rebalances happen every twelve bars, with two early
  reviews while the probe is young, a 3.5%-of-equity minimum trade size
  and a twelve-bar cooldown per symbol. The one exception is a crash
  trim when the median symbol drops more than 3% inside three hours.
  Hourly churn was the single biggest cost in local replay, so the bot
  is deliberately patient.
- **Tilt inside the budget.** Weights lean toward momentum and trend,
  away from the most volatile names, with a bonus for a stabilising dip
  inside an intact uptrend. A mild prior favours the deeper pools
  (SOL, WETH, JitoSOL) over the thin meme pools where price impact is
  several times larger. No symbol may exceed 24% of equity, and a name
  up more than 9% in a day at its highs is capped at 16% instead of
  being chased.
- **Drawdown brake.** As equity falls 4%, 7% and 10% below its peak,
  the gross ceiling steps down to 62%, 40% and 22%. There is no
  per-symbol stop; in replay it only whipsawed positions the regime
  signal was already trimming more cheaply.

## Local results (dev window, as graded by the kit)

The published dev window is a falling market, which flatters any
strategy that can hold cash, so read these numbers as a sanity check,
not a forecast:

| | Net PnL | Max drawdown | Trades |
| --- | ---: | ---: | ---: |
| Tidepool | −$427.94 | 4.90% | 57 |
| Buy-and-hold baseline | −$869.34 | 10.92% | 7 |

Margin over buy-and-hold on dev: **+$441.40** on $10,000 starting
capital, guardrails met, zero rejected orders, and the two sandbox
executions reproduced byte for byte. At double fees the bot scores
−$477.26 against the baseline's −$887.60. In my own slice replay of the
dev window, 72-hour windows starting every twelve hours beat
buy-and-hold in four of six slices; the two losing slices are a rising
window (margin about −$103) and a flat one (about −$29). That is the
known weakness: in a strong, broad rally the probe and the regime lag
leave cash on the table that selection has to earn back, and sometimes
it does not.

## Running it

The grader runs `python3 -P -s main.py` and feeds the protocol on
stdin. There is nothing to install and nothing to configure.

## License

MIT — see `LICENSE`.
