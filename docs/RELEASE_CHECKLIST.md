# Windows release checklist

## Release inputs

- [ ] Use the Windows 11 x64 laptop with a clean Python 3.11 virtual environment. VM validation is intentionally omitted per user request; record that this is not clean-machine testing.
- [ ] Generate, review, and retain a hash-pinned lock for the exact release Python/architecture. Install only from that lock.
- [ ] Confirm `LIVE_TRADING_ENABLED=false`, no authenticated live-order adapter, and no secret values in the source tree, build inputs, logs, or installer staging directory.
- [ ] Install an organization-approved, currently valid code-signing certificate with a private key in the current user's certificate store; keep the private key out of the repository.
- [ ] Run `pytest -q`, Ruff, `mypy src`, `pip check`, `compileall -q src scripts`, and `pip-audit`; record exact outputs.
- [ ] Review provider/readiness output. Do not turn unconfigured external sources into healthy placeholders.

To create or refresh the Windows/Python 3.11 lock on the laptop, install `pip-tools` in a temporary environment, run `piptools compile` with hashes, review the result, then create the actual release environment from it:

```powershell
py -3.11 -m venv .venv-lock
.\.venv-lock\Scripts\python.exe -m pip install pip-tools
.\.venv-lock\Scripts\python.exe -m piptools compile --resolver=backtracking --generate-hashes --allow-unsafe --extra dev --output-file requirements-win-py311.lock pyproject.toml
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-win-py311.lock
```

`--allow-unsafe` is deliberate: it pins `pip` and `setuptools` so the release environment's bootstrap tools are included in dependency auditing.
The generated lock is a release input and must be reviewed and retained with the release source; the release script refuses to build without it.

## Build and artifact verification

1. Install the reviewed development/build dependencies and WiX Toolset v4+.
2. From the repository root run `.\scripts\build_windows_release.ps1 -Sign -CertificateThumbprint YOUR_CERTIFICATE_THUMBPRINT`. The build requires a valid code-signing certificate and `signtool.exe`, signs and verifies the application executable before packaging and the MSI after building, generates one HKCU registry key path per installed payload file and uninstall cleanup entries for installer-created profile folders, then runs standard WiX MSI ICE validation. Do not suppress ICE failures.
3. The script creates an x64 per-user MSI, signed application executable, CycloneDX JSON dependency SBOM, SHA-256 files, and a release manifest containing the executable hash and signature status. Review the SBOM scope: `pip-audit` may omit the unpublished local package and is not a substitute for a clean locked build inventory.
4. Validate MSI metadata, file inventory, and checksums from a separate standard-user account on the laptop. Do not publish if the script, WiX, dependency audit, or signature verification fails.
5. Verify the Authenticode signatures and timestamps on both `SAKTRIX.exe` and the MSI independently. No private key or certificate is embedded in the repository.

## Unsigned prerelease exception

- The only unsigned build mode is `-PrepareForSignPath`, which requires a new or empty dedicated `-OutputDirectory`; the default build still refuses to run without `-Sign`.
- The GitHub Actions workflow creates a public prerelease only from a tag matching `v<VERSION>-unsigned.<number>`. Its MSI, release title, and release notes identify it as an **UNSIGNED PRE-RELEASE**.
- Verify the release manifest reports `signed: false` for both the executable and MSI. Never describe or use this as a signed/production release, and do not install it for routine use.
- Publication is not evidence of SignPath acceptance or affiliation. A signed release still requires explicit project acceptance and a human-approved signing workflow, or an eligible code-signing certificate.

## Installer lifecycle and platform checks

- [ ] Install as a standard non-admin user in a separate local Windows account on the laptop. This same-machine check is not equivalent to a clean VM test.
- [ ] Verify the application is installed under `%LOCALAPPDATA%\Programs\Sakhakot Digital Labs\SAKTRIX`.
- [ ] Verify data is created under `%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX` and is not included in the MSI.
- [ ] If a previously signed release is available, upgrade it with paper data and verify balances/ledger recovery and SQLite audit/market records. Never install the unsigned fix5 candidate; if there is no signed prior version, record upgrade testing as not performed.
- [ ] Uninstall and verify the user data directory remains. Reinstall and verify recovery from that directory.
- [ ] Exercise legacy-file migration from a stopped previous-version installation; verify source copies remain and conflicts produce a warning.
- [ ] Run backup and restore checks; verify the backup via SQLite integrity checks and reconcile paper ledger state.
- [ ] Repeat install, upgrade, uninstall, migration, and recovery on Windows 10 only if Windows 10 is added to the supported platform matrix.
- [ ] Visually inspect 1366x768, high-DPI/mixed-DPI, keyboard-only navigation, screen-reader labels, resize behavior, and error/offline/stale states on real Windows hardware.

## Safety status

- Runtime duration, strategy performance, and profitability are not evaluated by the release build or telemetry diagnostic.
- [ ] Keep live mainnet trading **NO-GO**. A live-trading proposal requires separate authorization, threat/safety review, account-security design, and new validation.

## Signed update recovery design (not implemented)

No automatic updater is shipped. Any future updater must accept only a signed release manifest authenticated against a pinned publisher certificate, verify the MSI Authenticode signature and artifact hash before staging, and use HTTPS transport. It must install into a versioned staging directory, retain the previous known-good application until startup-health checks pass, and restore the prior binaries if verification, migration, or startup fails. User data is stored outside the install directory and must never be deleted or overwritten by update rollback. Rollback must preserve the failed release logs and report the failure to the operator; it must not retry a live or paper order action.
