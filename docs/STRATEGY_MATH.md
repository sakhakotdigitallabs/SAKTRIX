# Strategy mathematics

## Indicators
- EMA: `EMA_t = Price_t × 2/(period+1) + EMA_(t-1) × (1-2/(period+1))`
- RSI: `100 - 100/(1 + average_gain/average_loss)` with a 14-period input.
- ATR: rolling mean of the true range; true range is the maximum of high-low, absolute(high-previous close), and absolute(low-previous close).
- VWAP: cumulative(typical price × volume) / cumulative(volume).

## Spread
`spread_pct = ((ask-bid)/((ask+bid)/2))×100`.

## Risk
- Maximum planned loss budget is equity × 0.5%.
- Position size is loss budget divided by absolute(entry-stop).
- Remaining reserve is equity minus notional, fees and estimated slippage.
- Minimum reserve is 40%, maximum daily drawdown is 2.5%, and only one position is allowed.

## Stop and target
The ATR stop is entry minus ATR × configured multiplier. Structural pullback setup entry is bounded by recent EMA information. Target is entry plus stop distance × 2.

No stop guarantee is assumed.
