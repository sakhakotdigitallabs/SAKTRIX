# SAKTRIX user guide

## What this application does

SAKTRIX is a local-first research workstation with public market data, charts, source-linked intelligence views, strategy opportunities, a paper portfolio, and an operator monitor. It is not a broker or exchange order-entry application.

**Paper only:** `LIVE_TRADING_ENABLED` defaults to `false`. The UI displays `PAPER ONLY / LIVE LOCKED`; no authenticated live-order adapter or live mainnet order connection is included. Readiness is a dry-run validator and never places an order. Ranked opportunities and TradeBriefs are advisory; execution remains behind the paper risk guard.

## Optional Binance Spot Testnet account check

Settings offers an opt-in, read-only connection check. Use only API credentials created for Binance Spot Testnet; never enter a mainnet key. Save/replace stores the credential pair in Windows Credential Manager, not in Qt settings or a plaintext file. The connection button performs a signed account read; it does not place or cancel orders. Disable the setting or remove the stored credentials when finished. Public market data does not require credentials.

## Daily operation

1. Start SAKTRIX and wait for local paper-ledger recovery and the market-data loading state to finish.
2. Check the execution badge, feed age, and stale/disconnected warnings before interpreting a signal. A stale feed pauses paper entries and produces an operator alert.
3. In Markets, optionally select **Refresh filtered top 10** to query Binance Spot trading rules, 24-hour USDT volume/spread, and daily history at least 30 days old. The active list changes only after a complete successful discovery; a failed or empty refresh leaves the current symbols active. This is a research universe ranked by observed volume, not a coin-pump detector or trade recommendation.
4. Use Charts and Markets for observed public data; use Global Intelligence for evidence. A provider marked `UNCONFIGURED` or `DISABLED` has not supplied real evidence.
5. Review the ranked queue and TradeBrief explanation, conflicts, and risk verdict as research only. It does not submit an order.
6. Inspect paper positions, monitor alerts, and the append-only audit log. Provide a reason when using an available manual operator override.
7. Use Readiness for a fail-closed dry run before any supervised paper soak. A green check is not authorization for live trading.

Dark/light themes, window size, selected tab, and splitter position are stored in per-user Qt settings. `Ctrl+1` through `Ctrl+9` select tabs, `Ctrl+R` resets chart navigation, and `Ctrl+Shift+T` toggles the theme.

## Smoke and soak checks

Use the bounded public-feed smoke command to verify the telemetry databases and live public Spot market-data path:

```powershell
python scripts\soak_smoke.py --public-stream --duration-seconds 30 --symbol BTCUSDT --interval 1m --json
```

It uses unauthenticated public Binance data, backfills public candles, and never creates orders. Its duration is capped at 3,600 seconds; it is a smoke/checkpoint diagnostic, not evidence of extended-run reliability or profitability. The command records whether UI/thread, Future, and asyncio exception capture was active and persists observed exceptions instead of assuming a zero count.

`python scripts\soak_status.py --json` reads the configured SQLite telemetry and reports observed integrity, exception-coverage, and live-gate checks. It does not evaluate runtime duration or profitability. “Stale-feed pause audit events” are monitor pause records; “Market-health STALE transitions” are feed-health state rows, so the counts need not match. A previous session without the exception-telemetry coverage marker remains unverifiable and fails that criterion.

The separate `python -m scripts.desktop_soak --duration-seconds 60 --headless --json` command measures UI startup, tab-switch responsiveness, and memory retention only. It does not connect to a public feed and is not a market-data or paper-soak check.

The desktop currently has no approval queue or Approve / Edit Size-Stop / Reject controls, and it has no connected paper order-creation flow. TradeBriefs are advisory; the `OrderManager` approval-token API is not wired to desktop controls. Do not treat a ranked signal as approved or route around the paper approval, TTL (maximum 60 seconds), or price-drift checks.

## Data and backups

On Windows, paper and audit data is under `%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX`; see [backup and recovery](DATABASE_BACKUP_RECOVERY.md). Back up before replacing the application or manually reconciling duplicate legacy data. The installer is designed to keep this directory when binaries are upgraded or uninstalled.

To create a backup, close SAKTRIX and run:

```powershell
python -m scripts.backup_user_data D:\Backups\SAKTRIX-YYYY-MM-DD
```

## Optional provider credentials

No external provider becomes active just because a credential is present. Social and licensed providers are still unconfigured until a real authorized adapter is implemented and reviewed. On Windows only, the credential management CLI prompts for values without echoing them:

```powershell
python scripts\manage_secret.py add PROVIDER_ID CREDENTIAL_NAME
python scripts\manage_secret.py replace PROVIDER_ID CREDENTIAL_NAME
python scripts\manage_secret.py delete PROVIDER_ID CREDENTIAL_NAME
```

Never put credentials in command-line arguments, `.env`, issue reports, or logs. Credential Manager support is not available on non-Windows platforms.

## Troubleshooting

- **Recovering or blocked paper controls:** allow local ledger reconciliation to finish; inspect the explicit error and preserve the data directory before attempting repair.
- **Stale/disconnected feed:** do not rely on new signals. Check the status message and retry through the UI after the network recovers; paper entries remain risk-gated.
- **Provider says unconfigured:** expected until an approved provider client, credentials, feature flags, and health checks exist.
- **Readiness fails:** resolve the listed clock, ledger, or configuration check. Do not bypass the fail-closed gate.
- **Soak report fails:** run `python scripts\soak_status.py --json`; it is read-only and requires real telemetry and a completed soak window, not a short smoke bootstrap. Exception totals are only verifiable for sessions whose start marker confirms active capture.

See [known limitations](KNOWN_LIMITATIONS.md) for what has not been validated in long-duration or real hardware runs.
