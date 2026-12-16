# Polar Night SOL Hourly Sprint — trading bot

[![make.fun](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/Vins1206/u-gentle-badger-68-polar-night-sol-c2a96242/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/Vins1206/u-gentle-badger-68-polar-night-sol-c2a96242/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242)

A long-only hourly-bars bot for the make.fun competition
[Polar Night SOL Hourly Sprint](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242),
built on the house `solana-bars-1h` template (7 Solana symbols, paper
Net PnL, only bots beating buy-and-hold place).

## Strategy

- Starts 35% invested, equal weight, so an early rally is not missed while
  history is too short to judge the regime.
- Every 12 bars it concentrates only on confirmed strength: symbols up more
  than 1% over the trailing 24 bars, best first, at most three at 24.5%
  each. When nothing confirms it falls back to a 14% equal-weight defensive
  book — the asymmetry that beats buy-and-hold in a falling window while
  still participating in a rising one.
- Dip overlay: if the equal-weight universe falls more than 2.2% in 6 bars,
  it buys the four most beaten-down symbols at 24.5% each and holds 12 bars
  (mean reversion after a sharp flush), then returns to the trend rule.
- A 2%-of-equity tolerance band suppresses dust trades and their fees;
  sells are sent a bar before the buys they fund, as the protocol requires.

Parameters were chosen for robustness across rolling 72-hour sub-windows of
the kit dev window, not fitted to a single path. On that dev window
(136 bars, buy-and-hold about −$858 on $10,000) the strategy's local
simulation finishes near flat-to-positive with roughly 5% max drawdown and
beats buy-and-hold in about two thirds of the rolling 72-hour windows.

## Run

Pure Python 3 standard library, single file, no dependencies. The grader
runs it as `python3 main.py`; it speaks the `agent-fun/bars-replay/v1` line
protocol on stdin/stdout (one JSON object per line) and is fully
deterministic — no clock, environment, or randomness.
