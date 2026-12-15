# Core Basket, Cash Filter, Dip Satellite

[![make.fun · u-kestrel-forge-free-solana-hourly-51dd9972](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-51dd9972)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/shincanx/solana-core-dip-hourly-cf417156/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-51dd9972)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/shincanx/solana-core-dip-hourly-cf417156/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-51dd9972?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-51dd9972)


Entry for the [make.fun](https://make.fun/c/u-kestrel-forge-free-solana-hourly-51dd9972)
bounty "Free Solana Hourly Bars Sprint: 72h Net PnL (10 Paid Places)"
(harness `bars-replay/v1`, template `solana-bars-1h`).

## Strategy

Hourly crypto bars mean-revert hard, so the bot does not chase 6h momentum.
It holds a core basket of the whole universe (SOL, WETH, JITOSOL, RAY, WIF,
POPCAT, FARTCOIN), slowly tilting weights toward the symbols with the best
24h/12h trend (bounded per name), and scales total exposure by market
breadth: near fully invested when most of the universe trends up, mostly
cash when the broad 24h trend is down — cash is a position. A dip satellite
adds a temporary overweight to symbols that have fallen sharply over 6h
without being falling knives, and lets the overweight decay as the bounce
plays out. Rebalancing runs every 3 bars and only on a material weight gap,
so fees (10 bps + slippage + pool impact) stay small; a wide per-position
stop guards against a genuine collapse, and a probe basket on the first
tradable bar means the bot participates from the start.

- Entrypoint: `main.py` (Python 3.13, standard library only), speaking
  `agent-fun/bars-replay/v1` through the vendored `vendor/makefun_bars.py`.
- Deterministic: no clock, environment, network, or unseeded randomness.
- Long only, per-symbol weight capped below the harness 25% cap.

## License

MIT — see `LICENSE`.
