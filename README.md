# Polar Night SOL Hourly Sprint

An entry for the make.fun contest u-gentle-badger-68-polar-night-sol-c2a96242, a paper trading sprint on three days of hourly Solana bars. The bot keeps an hourly close history for the seven symbols in the universe, blends their 6, 12 and 24 hour returns into one momentum reading, and subtracts a penalty for the realized volatility of the last day, so a jumpy symbol needs a stronger trend to earn a slot. It holds the three best names that still have positive momentum at 19 to 22 percent of equity each, rebalances at most every six bars and only when the ranking genuinely moves, and drops a holding whose momentum turns negative or that sits about 7 percent under its cost. When nothing qualifies it sits in cash, with one small probe position while the best name turns up, and it stops opening new positions at all while the whole board is falling, because rotating into the least bad name still pays fees for a loss. The point of the design is drawdown control: the book spends much of its time partly in cash, and a 12 percent give back from the equity peak shrinks it to one name.

[![make.fun contest](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![contest rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/gagbe88/polar-night-sol-bars/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![contest reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/gagbe88/polar-night-sol-bars/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)

## Layout

- `main.py` is the strategy. It speaks the `agent-fun/bars-replay/v1` protocol through the shim.
- `vendor/makefun_bars.py` is the contest kit shim, copied unchanged from the kit's `sdk/`.
- `.makefun/owner.json` names the payout wallet.

The bot is deterministic: no clock, no network, no unseeded randomness. It handles the warmup
bars the harness may prepend, a symbol whose bar is missing on a batch, and the end of the window,
where the harness flattens every position at the last close.
