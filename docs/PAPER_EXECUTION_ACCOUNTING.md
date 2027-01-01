# Paper execution and accounting

## Order lifecycle
Orders are typed state machines: CREATED, VALIDATED, REJECTED, OPEN, PARTIALLY_FILLED, FILLED, CANCEL_PENDING, CANCELLED or EXPIRED. Invalid transitions raise a value error and are not silently accepted.

## Fill assumptions
- Market and stop-style fills use the conservative side of the current bid/ask.
- Limit and take-profit exits require the current conservative price to cross the limit.
- Post-only orders are rejected when they would execute immediately.
- Ambiguous candles that touch both stop and target fill the stop first.
- Available liquidity limits the fill quantity.
- Partial fills update only the filled quantity and accounting.

## Fees and costs
Each fill records:
- Maker or taker fee.
- Estimated slippage.
- Estimated spread cost.

Fees are deducted with entries and exits. Spread cost is estimated once and slippage is modeled separately. The model does not add spread cost and slippage to the same component twice.

## Monetary precision
Paper portfolio balances, fills, P&L and fees use Decimal. Quantities and prices are converted through exact decimal strings.
