# Backtesting limitations

- The replay engine is event-driven at the candle level.
- A stop or target is processed using subsequent candle high/low values.
- Entry, stop and target fills include configurable slippage.
- Spread is modeled as an entry cost.
- Partial fills are not yet implemented.
- Gaps can stop or target at the adverse stop/target price rather than guarantee a fill at a better price.
- Historical quote spreads may differ from live book data and are not recreated without historical ticker data.
- Synthetic test outcomes must not be interpreted as profitability evidence.
