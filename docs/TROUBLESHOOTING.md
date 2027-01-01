# Troubleshooting

## The application will not start
- Confirm Python and PySide6 are installed.
- Confirm `LIVE_TRADING_ENABLED` is `false` or unset.
- Review the latest status text in the Home activity panel.

## No candles appear
- Check firewall and proxy access to `api.binance.com` and `stream.binance.com`.
- Restart the application after network recovery.
- Confirm the computer clock is synchronized; stale event timestamps activate risk warnings.

## Simulated buy is rejected
- This is intentional when notional or quantity is below configured minimum filters.
- Confirm the paper balance is sufficient to cover notional plus fees.

## Tests fail
- Run `python -m pip install -e ".[dev]"`.
- Run `python -m pytest -q` from the repository root.
