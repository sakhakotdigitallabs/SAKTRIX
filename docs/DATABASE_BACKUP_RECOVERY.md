# User-data location, backup, and recovery

## Location and migration

On Windows, durable data is stored per user under:

```text
%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX\
```

SQLite databases, the JSONL paper ledger, and snapshots are in `data\`; rotating worker and strategy logs are in `logs\`. Non-Windows development uses `$XDG_DATA_HOME/saktrix` or `~/.local/share/saktrix`. `SAKTRIX_DATA_HOME` can explicitly redirect the data root; it is a path override, not a credential setting.

On first use, SAKTRIX copies each recognized legacy file from the prior working directory (and the frozen executable directory where applicable) into the per-user location. SQLite files are copied using SQLite's backup API so committed WAL content is included. The source is never deleted. If a target already exists, it remains authoritative and the legacy file is left untouched with a warning; compare or back up both copies before manual reconciliation. Failed migrations preserve the original and surface the error rather than creating a success-shaped empty replacement.

## Create a backup

Stop SAKTRIX before a full backup so the JSONL ledger and logs are quiescent. Create a new, empty destination path outside the data directory:

```powershell
python -m scripts.backup_user_data D:\Backups\SAKTRIX-2026-12-30
```

The command uses SQLite's online backup API for the execution, intelligence/audit, and market databases, and copies paper ledger/snapshot and log files. It refuses to overwrite an existing backup directory. A failed command may leave a partial destination; label it incomplete and use a new destination for the retry.

## Restore

1. Stop SAKTRIX and preserve a separate copy of the current data directory.
2. Verify the backup files and any supplied SHA-256 manifest.
3. Restore only the required files to the per-user `data\`/`logs\` paths; do not merge SQLite database files or copy a live `-wal`/`-shm` sidecar into an open database.
4. Start SAKTRIX and review paper-ledger reconciliation, audit continuity, and the readiness screen before resuming the supervised paper soak.

Corrupt SQLite databases are quarantined by the market store when that recovery path is invoked. Never delete the quarantined source until a separate verified backup is available.

## Upgrade and uninstall policy

The MSI installs binaries separately under `%LOCALAPPDATA%\Programs\Sakhakot Digital Labs\SAKTRIX`. Upgrade/uninstall authoring does not own or remove `%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX`; user data is preserved unless the operator explicitly removes it. Back up data before upgrades or manual cleanup.
