# Stock Options Selling Research

This repository is used for historical NSE options research, stock RSI studies, and options-strategy backtesting.

## Active research branches

- `feature/historical-options-backtest` — historical market-data research and stock RSI/options backtests.
- `research/covered-call-four-stock` — four-stock covered-call research.
- `research/daily-rsi-covered-call-paper-portfolio` — daily RSI covered-call portfolio experiments.
- `research/weekly-rsi-reversal-2026-12-07` — weekly RSI reversal study.
- `feature/angelone-weekly-rsi-execution` — Angel One execution research.
- `docs/shared-fundamentals-contract` — shared research documentation.

## Data and result retention

Large NSE datasets and backtest outputs are retained as GitHub Actions artifacts rather than committed into the source tree. Preserve original data and distinct experiment outputs; remove only confirmed duplicate artifacts after verifying their contents and digests.

## Research standard

A successful workflow run or code test is not evidence of profitability. Strategy results must be independently checked for data coverage, execution assumptions, costs, position sizing, and portfolio accounting before being treated as verified.
