# 0.7 out-of-sample status

No live historical profitability evidence has been generated in this milestone. The implementation provides chronological split and walk-forward boundary helpers and deterministic synthetic tests, but the synthetic datasets do not constitute Binance out-of-sample evidence.

The strategies remain unvalidated research hypotheses.

Required before claiming strategy evidence:
1. Use persisted closed 15-minute, 1-hour and 4-hour candles.
2. Freeze all configuration before the test period.
3. Replay only candles available at each decision timestamp.
4. Produce train, test and walk-forward reports.
5. Use fee and slippage sensitivity ranges.
6. Enforce a minimum trade-count threshold.
