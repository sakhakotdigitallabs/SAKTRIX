# Security documentation

## Data boundaries
- Only public Binance REST and WebSocket endpoints are used.
- No authenticated account endpoints are called; this build has no live-order adapter.
- Optional provider credentials can be managed in the per-user Windows Credential Manager with `scripts/manage_secret.py`. Credentials are not read from environment variables, `.env`, or persisted application settings. The current optional provider adapters are not implemented and remain unavailable even when a secret is stored.
- Windows Credential Manager access is explicitly unsupported on non-Windows systems; tests inject an in-memory API only to verify lifecycle semantics.
- Remove any pre-existing plaintext credentials from local `.env` files after migrating them manually. SAKTRIX does not auto-import or delete local secrets.
- Startup refuses `LIVE_TRADING_ENABLED=true`.
- Paper trades never call an exchange order endpoint.
- The readiness action performs dry-run validation only and uses the public Binance server-time endpoint; it does not authenticate or place orders.
- External evidence adapters remain unconfigured unless an authorized adapter and its required credentials/feature flags are supplied. No placeholder provider data is generated.
- Durable databases, paper ledgers, snapshots, and logs use the per-user app-data root documented in `DATABASE_BACKUP_RECOVERY.md`; upgrade/uninstall packaging must preserve it.
- Release bundles must not include `.env`, Credential Manager contents, local databases, logs, or operator data.

## Validation
- External OHLCV data is checked for finite and positive prices, valid volume and positive timestamps.
- REST payload shape is checked before parsing.
- Malformed live candles are ignored and logged in the status channel.
- Binance REST origins must use HTTPS and public WebSocket origins must use WSS; configured origins reject embedded credentials, non-root paths, queries and fragments.
- SEC User-Agent values reject control characters and values longer than 256 characters.

## Operational controls
- Network failures are surfaced and retried.
- Reconnection backoff is exponential with bounded delay and jitter.
- The ledger is append-only JSON Lines and contains only simulated trade facts.
- Execution and intelligence SQLite persistence run on dedicated writer threads; audit rows reject update and delete operations.
- Operator pause/resume actions require a reason and are recorded with a correlation ID and UTC/epoch-millisecond timestamp.
- No secrets are written to source code or logs.

## Dependency controls
- Dependencies are version-bounded in `pyproject.toml`.
- Use `pip-audit` and `pip check` in release verification.
- No checked-in resolved lock exists yet. Before release, use a clean Windows 11 x64 / Python 3.11 build environment to generate and review a hash-pinned lock, then build only from that reviewed environment. Do not treat an unpinned developer environment's SBOM as the released dependency inventory.
- `scripts/build_windows_release.ps1` produces an unsigned per-user MSI by default, CycloneDX dependency SBOM, SHA-256 files, and a release manifest. Signing is opt-in and requires a certificate already installed in the current user's certificate store; no certificate or signing secret is stored by the script.

## Update and rollback boundary
- Automatic updates are not implemented. Future update packages must be code-signed and verified before installation, downloaded over HTTPS, staged beside the current application, and installed transactionally.
- A failed signature, hash, version, or startup-health check must leave the current version and user data untouched and restore the prior application binaries. The updater must not run migrations that delete or overwrite operator data; backup/restore remains an explicit operator-controlled action.
- Never update an MSI or application binary based only on a server-provided URL or unsigned manifest. Release manifests and signatures must be authenticated against a pinned publisher certificate.
