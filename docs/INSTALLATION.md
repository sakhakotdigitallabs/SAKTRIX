# Install and validate SAKTRIX

## Developer install

Use Python 3.11 or newer:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
saktrix
```

No `.env` file is needed to start the paper-only workstation. Provider settings are not secret-bearing defaults; provider credentials are only managed through Windows Credential Manager. See [security documentation](security.md).

## Validation

```powershell
python -m pytest -q
python -m ruff check .
python -m mypy src
python -m pip check
python -m compileall -q src scripts
pip-audit
```

## Windows MSI build

See [the release checklist](RELEASE_CHECKLIST.md). It requires a reviewed, hash-pinned dependency lock, clean Windows x64 environment, PyInstaller, WiX Toolset v4+, SBOM/dependency review, and VM install/upgrade/uninstall tests. `scripts\build_windows_release.ps1` produces an unsigned per-user MSI by default. A signature is produced only when explicitly requested with a certificate already installed in the current user's certificate store.

## User data

On Windows, durable user files are stored under `%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX`. Upgrades and uninstall are designed to preserve this directory. Use `python -m scripts.backup_user_data <new-backup-directory>` while the application is stopped; see [backup/recovery](DATABASE_BACKUP_RECOVERY.md).
