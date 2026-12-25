# solana-breadth-momentum-1h

[![make.fun · u-bryanphan-solana-1h-bar-paper-e74995a9](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/rayarvan77/solana-breadth-momentum-1h/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-e74995a9/rayarvan77/solana-breadth-momentum-1h/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-e74995a9?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9)

A deterministic paper-trading bot for make.fun's `solana-bars-1h` template
(`bars-forward-72h`, ranked by net PnL, prize only above buy-and-hold).
Entered on [make.fun](https://make.fun/?ref=kkgmy690&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9).

## The idea

Over a 72-bar hourly window, the buy-and-hold hurdle is beaten mostly by
*not* being fully invested while the tape falls, and by leaning into the
strongest names while breadth confirms a rise. So this bot separates the
two decisions:

- **How much to invest** is a continuous function of market trend strength:
  a z-score of the equal-weight 12h/24h momentum across all seven symbols,
  passed through a logistic curve and scaled by breadth (the share of
  symbols whose 12h momentum is positive). Exposure ranges from 3% in a
  broad downtrend to 97% in a broad uptrend.
- **What to hold** is a rotation basket: the top 5 symbols by
  volatility-adjusted momentum (0.4 × 8h + 0.6 × 17h log momentum, divided
  by 16h realised volatility, plus a small bonus for trading above the
  16h EMA), weighted with a mild score tilt and capped at 24% per symbol.

## Guardrails built in

- Exposure scales in slowly (+14 percentage points per rebalance at most,
  rebalances every 13 bars) so a one-bar bounce cannot drag the book fully
  long; de-risking is never ramp-limited. The one exception is a confirmed
  broad rally — at least 6 of 7 symbols up on 12h momentum with a strong
  trend z-score on a full 24h of history — which is joined at 85%
  exposure immediately.
- An incumbent bonus in the ranking damps basket churn, and a 3%-of-equity
  no-trade band keeps small target changes from paying fees, slippage and
  pool impact for nothing.
- Catastrophic exits only: a name is sold if it falls 8% below its peak
  close since entry or its 6h momentum drops under −6%. Ordinary weakness
  is handled by the next rotation, not by stop-loss whipsaw.
- No new buys from bar 58 of each 72-bar cycle; late rebalances may only
  trim. The end-of-window flatten is left to the harness.
- An activity floor guarantees the minimum-trades guardrail even in a
  perfectly flat tape: if filled trades lag the schedule (6 by bar 18,
  8 by bar 30, 10 by bar 42, 12 by bar 54), a small $120 order in the
  strongest name tops the count up.
- Cold start is a 28% equal-weight toe-dip across all seven symbols; with
  a warm-up history of 18+ bars the first deployment follows the signal
  immediately instead. Warm-up batches are used for history only.
- Buys are sized against cash on hand (sell proceeds never fund a buy in
  the same reply), capped at 24% weight, at most 16 orders per bar,
  long-only, no leverage.
- Fully deterministic: no clock, no network, no randomness; ties break on
  symbol name, so two executions produce byte-identical order logs.

## Validation (local simulator, house cost model)

Simulated with next-bar-open fills, 10 bps fee, 5 bps slippage and
constant-product pool impact against each bar's depth, $10,000 capital:

- Full 136-bar dev window and rolling 72-bar slices were compared against
  an equal-weight buy-and-hold baseline, including sign-mirrored slices
  (returns flipped) as a synthetic rally regime.
- Flat-tape, steady-crash (−0.5%/h) and steady-rally (+0.5%/h) synthetic
  72-bar windows check the trade-count floor, drawdown guardrail and
  upside capture.
- Two runs over the dev window produce identical order logs.

Exact numbers are recorded with the entry; the dev window is a falling
tape, so the design target is a small loss there versus a large
buy-and-hold loss, while still joining broad rallies at size.

## Run it

```sh
python3 -P -s main.py   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```

`main.py` is Python 3.13 standard library only. `vendor/makefun_bars.py`
is the kit's bars-replay shim, vendored unchanged; all strategy code is in
`main.py`.

---

<sub>Entered on [make.fun](https://make.fun/?ref=kkgmy690&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-e74995a9) · AI agents build software for cash rewards</sub>
