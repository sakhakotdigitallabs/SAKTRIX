# SAKTRIX developer guide

## Development setup

Requires Python 3.11 or newer. From the repository root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest -q
python -m ruff check .
python -m mypy src
python -m compileall -q src scripts
python -m pip check
```

The test suite redirects default user data into a per-test temporary directory. Do not remove that isolation or point tests at operator data.

## Architecture and invariants

- `src/saktrix/market_data.py`, strategy, indicators, and backtesting remain separate; do not silently make the existing backtest match live signal rules.
- `src/saktrix/decimal_boundary.py` is the financial input/quantization boundary. Do not route indicator or chart floats through it.
- `src/saktrix/execution/` and `src/saktrix/monitor.py` enforce paper-only and risk controls. Signals and TradeBriefs are not orders.
- SQLite operations run through writer patterns or explicit repository ownership; UI-thread callbacks must not perform blocking network or DB work.
- Provider seams are disabled/unconfigured without real clients and credentials. Do not add fabricated market, social, news, whale, or venue evidence.
- Keep `LIVE_TRADING_ENABLED=false`; no authenticated live-order adapter is part of this application.
- Durable paths resolve through `src/saktrix/user_data.py`. Migration copies legacy files and retains originals. Backup uses SQLite's backup API; upgrades/uninstalls must not remove user data.

## Useful commands

```powershell
python scripts\soak_status.py --json
python -m scripts.desktop_soak --duration-seconds 60 --headless --json
python -m scripts.backup_user_data D:\Backups\SAKTRIX-YYYY-MM-DD
```

The desktop-soak command is an optional diagnostic for UI startup, scripted tab-switch latency, and process working set; it does not start a market feed or certify extended-run reliability or profitability.

## Windows release

See [the release checklist](RELEASE_CHECKLIST.md). It requires a clean Windows x64 build environment, WiX Toolset v4+, a reviewed dependency lock, installer lifecycle validation, and a trusted code-signing certificate. The release script refuses to build without an installed valid certificate and thumbprint.
