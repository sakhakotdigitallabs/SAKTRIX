# Desktop Upgrade Report — Phases 2–6

> Historical report: duration-based soak recommendations and readiness statements below are retained as a record of earlier work, not as current release gates. The current release policy is in [the release checklist](RELEASE_CHECKLIST.md).

## Executive status and safety attestation

This report records the requested upgrade phases in order. Phase 2–6 engineering gates passed. Packaging source was syntax-checked, but a release MSI was not built because the reviewed Python 3.11 lock and WiX Toolset are unavailable in this workspace.

- `LIVE_TRADING_ENABLED` defaults to `false` in `src/saktrix/execution/config.py` and is `false` in `.env.example`.
- No authenticated live-order adapter or live mainnet order connection was added. The desktop soak harness fails closed if live trading is enabled.
- Market, intelligence, risk, and opportunity outputs remain paper/advisory. No fake feed or fabricated readiness pass was used.
- Indicator, strategy, and backtest math was not changed in these phases. Existing backtest/live differences remain documented and tested.
- The workspace is not a Git repository; no commit was attempted.

## Phase-by-phase execution log

### Phase 2 — Validated Decimal financial boundary

Added `src/saktrix/decimal_boundary.py` and routed financial input/quantization through it while preserving indicator/backtest float math. Added focused boundary tests and documented tick/lot behavior.

**Files**

- Added: `src/saktrix/decimal_boundary.py`, `tests/paper/test_decimal_boundary.py`
- Modified: `src/saktrix/paper/fee_engine.py`, `src/saktrix/paper/exchange_filters.py`, `src/saktrix/paper/portfolio.py`, `src/saktrix/paper/ledger.py`, `src/saktrix/paper/order_models.py`, `src/saktrix/paper/order_manager.py`, `src/saktrix/paper/fill_engine.py`, `src/saktrix/paper/simulator.py`, `src/saktrix/paper/execution_engine.py`, `src/saktrix/execution/risk.py`, `src/saktrix/execution/config.py`, `src/saktrix/execution/ledger.py`, `docs/architecture.md`

**Gate:** `pytest -q`: 152 passed; Ruff clean; `mypy src`: no issues in 90 source files; `compileall -q src scripts`: exit 0.

### Phase 3 — Windows secrets and secure transport

Added Windows Credential Manager lifecycle operations and secure-origin validation. Secret values are not accepted as CLI arguments or resolved from `.env`/environment variables. Non-Windows vault operations fail explicitly. No provider SDK was added.

**Files**

- Added: `src/saktrix/secret_store.py`, `src/saktrix/network_security.py`, `scripts/manage_secret.py`, `tests/test_secret_store.py`, `tests/test_secure_origins.py`
- Modified: `src/saktrix/market_data.py`, `src/saktrix/intelligence/connectors/binance_public.py`, `src/saktrix/intelligence/connectors/news.py`, `src/saktrix/intelligence/connectors/optional_provider.py`, `src/saktrix/intelligence/ingestion/config.py`, `src/saktrix/intelligence/ingestion/adapters.py`, `src/saktrix/intelligence/ingestion/worker.py`, `.env.example`, `docs/security.md`, `docs/architecture.md`, `tests/intelligence/test_evidence_ingestion.py`, `tests/intelligence/test_intelligence.py`

**Gate:** `pytest -q`: 159 passed; Ruff clean; `mypy src`: no issues in 92 source files; compileall exit 0; `pip check`: `No broken requirements found.` The local dependency audit reported `No known vulnerabilities found`; it skipped unpublished local package `saktrix-desktop 0.8.0`. Windows Credential Manager behavior was tested with an API double, not a live Windows user vault.

### Phase 4 — UI/UX and accessibility

Added dark/light design tokens, palette-aware chart treatment, accessible names, loading/empty states, a resizable Home splitter, saved window/tab/splitter/theme state, and shortcuts. Added a headless 1366×768 check at default and simulated 150% Qt scale. Updated a monitor-alert fixture for its explicit empty state.

**Files:** `src/saktrix/app.py`, `tests/intelligence/test_intelligence.py`, `tests/test_desktop_stability.py`, `docs/architecture.md`.

**Gate:** `pytest -q`: 159 passed in 5.49s; Ruff `All checks passed!`; `mypy src`: no issues in 92 source files; `compileall -q src scripts`: exit 0. The UI test passed at both simulated scale settings. Physical display, screen-reader, and mixed-DPI review remains outstanding.

### Phase 5 — Desktop performance and idle-soak harness

Added `scripts/desktop_soak.py` for isolated, no-feed UI startup, tab-switch/event-loop latency, and process working-set measurements. The harness uses temporary databases by default, records whether a feed started, and refuses live-enabled configuration. Made `IntelligenceStoreWriter.close_async()` idempotent so the test/app shutdown path can await the writer safely.

**Files:** `scripts/desktop_soak.py`, `tests/test_desktop_soak.py`, `src/saktrix/intelligence/persistence.py`, `tests/intelligence/test_evidence_ingestion.py`, `docs/architecture.md`.

**Gate:** `pytest -q`: 166 passed in 7.70s; Ruff clean; `mypy src`: no issues in 92 source files; compileall exit 0.

**Measured run:** `python -m scripts.desktop_soak --duration-seconds 60 --sample-interval-seconds 1 --headless --json` completed 60.0014 seconds with 60 samples and no market feed. Startup: 961.792 ms. Main-tab switch plus Qt event processing: 5.346 ms median, 14.037 ms p95, 18.783 ms maximum. Working set: 87,117,824 bytes initially, 88,043,520 peak, 87,986,176 at end; net growth 868,352 bytes.

These are one idle headless measurement, not evidence of leak-free operation. A comparable pre-optimization measurement was not captured, so no before/after improvement is claimed. No eight-hour desktop soak was run.

### Phase 6 — Per-user data, Windows packaging, and release documentation

Moved default durable files to `%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX` on Windows. Legacy migration runs on the background paper-recovery executor before persistence writers initialize or the market feed starts. Known legacy SQLite files are migrated with SQLite's backup API; originals are retained. Existing per-user files are never overwritten by legacy files. Added a SQLite-consistent backup command and tested path selection, migration, conflict handling, backup, startup-thread placement, and per-user MSI authoring.

Added a WiX v4+ per-user x64 MSI authoring file and PowerShell release script for PyInstaller staging, CycloneDX dependency SBOM, SHA-256 files, release manifest, and opt-in Authenticode signing. The script requires a reviewed `requirements-win-py311.lock`, 64-bit Python 3.11, `pip check`, and WiX. The lock is not present and WiX is not installed; no MSI or signed binary was created.

**Files**

- Added: `src/saktrix/user_data.py`, `scripts/backup_user_data.py`, `scripts/build_windows_release.ps1`, `installer/Package.wxs`, `tests/conftest.py`, `tests/test_user_data.py`, `tests/test_release_packaging.py`, `docs/USER_GUIDE.md`, `docs/DEVELOPER_README.md`, `docs/RELEASE_CHECKLIST.md`, `docs/DESKTOP_UPGRADE_REPORT.md`
- Modified: `src/saktrix/app.py`, `src/saktrix/database.py`, `src/saktrix/execution/ledger.py`, `src/saktrix/execution/worker.py`, `src/saktrix/intelligence/persistence.py`, `src/saktrix/paper/ledger.py`, `src/saktrix/paper/portfolio.py`, `src/saktrix/paper/persistence.py`, `src/saktrix/strategy/audit_logger.py`, `scripts/soak_status.py`, `scripts/desktop_soak.py`, `tests/intelligence/test_intelligence.py`, `README.md`, `docs/architecture.md`, `docs/security.md`, `docs/KNOWN_LIMITATIONS.md`, `docs/DATABASE_BACKUP_RECOVERY.md`, `docs/INSTALLATION.md`, `docs/INTELLIGENCE_ARCHITECTURE.md`, `docs/PAPER_RECOVERY.md`

**Gate:** `pytest -q`: 174 passed in 8.42s; Ruff `All checks passed!`; `mypy src`: no issues in 93 source files; `pip check`: `No broken requirements found.`; `compileall -q src scripts`: exit 0. The installed-package audit reported `No known vulnerabilities found` and skipped the unpublished local `saktrix-desktop 0.8.0`. PowerShell parser reported `PowerShell syntax: clean`; the WiX XML was well formed. Neither syntax check builds or executes an MSI.

## Verification matrix

| Gate | Phase 2 | Phase 3 | Phase 4 | Phase 5 | Phase 6 |
|---|---:|---:|---:|---:|---:|
| `pytest -q` | 152 passed | 159 passed | 159 passed | 166 passed | 174 passed |
| Ruff | clean | clean | clean | clean | clean |
| `mypy src` | 90 files, clean | 92 files, clean | 92 files, clean | 92 files, clean | 93 files, clean |
| `compileall -q src scripts` | exit 0 | exit 0 | exit 0 | exit 0 | exit 0 |
| `pip check` | — | no broken requirements | — | — | no broken requirements |
| `pip-audit --local` | — | no known vulnerabilities; local app skipped | — | — | no known vulnerabilities; local app skipped |

Phase 6 command outputs:

```text
pytest: 174 passed in 8.42s
Ruff: All checks passed!
mypy: Success: no issues found in 93 source files
pip check: No broken requirements found.
compileall: exit code 0, no output
PowerShell syntax: clean
WiX XML: well formed
pip-audit --local: No known vulnerabilities found
Skipped: saktrix-desktop 0.8.0 — dependency not found on PyPI and could not be audited
```

## Manual verification steps

- **Phase 2:** run the Decimal boundary tests with invalid NaN/Inf/negative inputs and tick/lot edge values; inspect representative paper fee/fill accounting and confirm indicator/backtest output paths remain unchanged.
- **Phase 3:** on a disposable Windows user profile, exercise Credential Manager add, replace, hidden prompt, and delete; verify the credential is absent from `.env`, persisted settings, and logs. Check accepted/rejected HTTPS and WSS origins. The native vault operation was not exercised in this workspace.
- **Phase 4:** on Windows hardware, inspect dark/light themes, shortcut focus, accessible names with a screen reader, empty/recovering/error/stale states, resizable splitter, and 1366×768 plus mixed-DPI layouts. Headless checks do not replace this visual pass.
- **Phase 5:** run `python -m scripts.desktop_soak --duration-seconds 28800 --sample-interval-seconds 60 --json` during an eight-hour desktop idle run; retain output and compare memory trends against a defined baseline. Run the separate supervised paper soak with a real public feed and review `python scripts/soak_status.py --json` over 14 consecutive days.
- **Phase 6:** after a reviewed lock exists, build on Windows 11 x64 with WiX, install/upgrade/uninstall as a standard user, preserve/restore a non-empty user-data directory, and verify signatures/checksums/SBOM on a second machine. No MSI was built here, so these steps remain release gates.

## Remaining real-world gates and manual checks

- **External feeds:** Telegram requires an authorized bot/token and allowlisted chats plus a maintained Bot API adapter; X requires an authorized API plan/token and adapter; Reddit requires approved OAuth application credentials and adapter; licensed on-chain/whale data requires an active vendor entitlement/key and vendor adapter. A second Spot venue requires a selected venue, public API documentation, real transport, and normalizer. None is configured or healthy in this build.
- **Backtest/live parity:** the documented differences are not fixed; `run_backtest` results are not live-signal parity evidence. No indicator or strategy math was altered.
- **Soak:** the 60-second idle UI run is not an eight-hour run and did not connect a market feed. The separate 14-day supervised paper soak is also not complete; require clean `scripts/soak_status.py --json` criteria and operator review.
- **Performance baseline:** no pre-optimization startup/action/memory baseline exists. Net working-set growth in a single 60-second idle sample is not a leak assessment.
- **Windows validation:** test MSI install/upgrade/uninstall with a non-admin user on a Windows 11 x64 VM after generating and reviewing the lock and installing WiX v4+. Verify user data survives upgrade/uninstall and legacy migration/restore.
- **Signing and updates:** no code-signing certificate or signed binary was present. Automatic update is not implemented; the signed-manifest/staging/rollback recovery design is documented in `docs/RELEASE_CHECKLIST.md` and `docs/security.md`.
- **Visual validation:** manually inspect a 1366×768 display, high-DPI/mixed-DPI setup, keyboard-only navigation, screen-reader labels, resize behavior, and error/offline/stale states.

## Readiness verdict

**HOLD** for declaring the 14-day paper-soak exit criteria complete until supervised runtime evidence is collected. The measured desktop harness is only an idle UI sample.

**NO-GO for live mainnet trading.** Live trading remains disabled; no authenticated live-order adapter exists. This report does not authorize live trading.

## Phase 7 — Agentic intelligence fusion and resilience contracts

### Read-only gap audit

Before Phase 7 edits, repository inspection verified these existing components:

- Evidence schema and boundary redaction; freshness/provenance/corroboration scoring; opposing-evidence and cross-venue contradiction findings.
- Advisory `TradeBrief` sizing via `RiskPreview`, append-only SQLite audit events, WAL execution ledger and paper fill records.
- `OrderManager` risk gating and idempotent order persistence, but no operator approval token, approval expiry, or price-drift check.
- Specialist research was a generic read-only wrapper; there was no QA-first fusion graph, explicit `NO-TRADE` packet, prompt-text containment contract, or Red-Team veto role.
- The desktop displayed ranked advisories and explicitly did not submit orders. It had no approval controls or connected order-creation workflow.
- Execution fill records already included costs, but no approval-to-submission-to-fill attribution, venue snapshot reconciler, calibration journal, execution-ledger backup/integrity API, or risk-policy diff helper existed.
- Existing live configuration defaulted off; no authenticated live-order adapter was found. Existing backtest/live behavior differences remain documented and unchanged.

### Phase execution and decisions

Added a bounded-state, advisory-only fusion graph that performs data-quality, feed-age, spread, depth/depth-age, clock-drift, rate-limit, and pump-extension checks before evidence/advisor work. Failed or unavailable mission inputs emit append-only `NO-TRADE` audit records. The desktop now displays the packet with its ranked brief. Default scalping and intraday profiles are distinct but unvalidated/disabled and have no thresholds, so they remain fail-closed. No trading math or backtest behavior was changed.

Quick/deep thinker interfaces are optional, text-only and read-only; no LLM package/provider is configured. Deterministic fallback is the default. Web/news/social text is passed as untrusted, redacted/sanitized context. The sanitizer is defense-in-depth and does not claim to detect every injection.

`OrderManager` now requires a gate-issued approval bound to the exact decision, correlation, symbol, side, order type, entry, quantity, limit/stop, TTL, and allowed price drift. The TTL is capped at 60 seconds. Simulated fills void on expiry or excessive fill-price drift, and audit records include operator action and approval state. The desktop still has no order-approval controls or order-submission flow; this is a guarded paper API contract, not an enabled desktop execution feature.

Added explicit-snapshot reconciliation and isolated-Futures-Testnet protection contracts only; neither has a venue adapter or performs network I/O. Fill ledger events now include approval/submission/fill slippage, spread and available-depth attribution. Intelligence persistence adds append-only calibration observations and Brier/expectancy/win-rate/profit-factor/max-drawdown summaries, partitioned by proof gate. No real calibration observations are present by default; likelihood stays `NOT ESTIMATED (n=0)`. Execution SQLite integrity/backup and `ExecutionConfig` policy-diff hooks are available, but policy comparison is not automatically run by the installer.

### Exact Phase 7 files

**Added**

- `src/saktrix/execution/protection.py`
- `src/saktrix/execution/reconciliation.py`
- `src/saktrix/execution/slippage.py`
- `src/saktrix/intelligence/calibration.py`
- `src/saktrix/intelligence/fusion_graph.py`
- `src/saktrix/paper/approval.py`
- `tests/execution/test_phase7_resilience_contracts.py`
- `tests/intelligence/test_calibration.py`
- `tests/intelligence/test_fusion_graph.py`
- `tests/paper/test_operator_approval.py`

**Modified**

- `src/saktrix/app.py`
- `src/saktrix/execution/__init__.py`
- `src/saktrix/execution/config.py`
- `src/saktrix/execution/ledger.py`
- `src/saktrix/execution/risk.py`
- `src/saktrix/intelligence/persistence.py`
- `src/saktrix/operator_view.py`
- `src/saktrix/paper/__init__.py`
- `src/saktrix/paper/execution_engine.py`
- `src/saktrix/paper/order_manager.py`
- `src/saktrix/paper/order_models.py`
- `tests/execution/test_execution_foundation.py`
- `tests/paper/test_paper_engine.py`
- `docs/architecture.md`
- `docs/KNOWN_LIMITATIONS.md`
- `docs/DESKTOP_UPGRADE_REPORT.md`

### Verification matrix

| Gate | Phase 6 baseline | Phase 7 result |
|---|---:|---:|
| `pytest -q` | 174 passed | 197 passed in 9.21s |
| Ruff (`ruff check src tests`) | clean | `All checks passed!` |
| `mypy src` | 93 source files, clean | 99 source files, clean |
| `pip check` | no broken requirements | `No broken requirements found.` |
| `compileall -q src scripts` | exit 0 | exit 0 |

Actual Phase 7 command outputs:

```text
pytest: 197 passed in 9.21s
Ruff: All checks passed!
mypy: Success: no issues found in 99 source files
pip check: No broken requirements found.
compileall: exit 0
Runtime check: LIVE_TRADING_ENABLED=false
Runtime check: testnet_enabled=false
```

No vulnerability-audit command was requested in this phase; the prior Phase 6 `pip-audit` limitation remains applicable.

### Manual verification

- Open the operator opportunity inspector with a public feed and confirm the packet shows `NO-TRADE`, gate reasons, missing source/health gaps, `NOT ESTIMATED (n=0)`, and `PAPER ONLY / LIVE LOCKED`; no order should be created by selecting a ranked signal.
- Exercise `OperatorApprovalGate` with APPROVE, EDIT_SIZE_STOP, and REJECT. Confirm exact symbol/side/type/size/stop/price binding, 60-second maximum TTL, append-only action records, and no order insert without a gate-issued approval.
- On a controlled paper fixture, approve a low drift threshold; verify an expired approval is canceled and a fill beyond the drift threshold is voided with an audit event. Verify an in-threshold fill stores slippage attribution in the execution ledger.
- Run snapshot-only reconciliation fixtures for missing local venue orders, orphan venue orders, quantity mismatch, and missing protective stop/target. Do not connect a live venue.
- Back up a disposable execution SQLite DB with `ExecutionLedger.backup()` and verify the copy with SQLite `PRAGMA integrity_check`; compare two `ExecutionConfig` values with `risk_policy_diff()`.
- Do not mark the scalping/intraday profiles validated based on unit tests. Populate calibration only from real, timestamped outcomes with the correct BACKTEST/PAPER/TESTNET proof gate.

### Remaining gaps and readiness verdict

- **Current readiness:** HOLD for the 14-day paper-soak exit. The new unit tests are not runtime soak evidence; 14 days of supervised public-feed paper telemetry remain outstanding.
- **Strategy validation:** no three-month paper/Testnet data set or fee/slippage out-of-sample validation has been collected. Require walk-forward/out-of-sample analysis including actual Spot fees and slippage; any future Futures qualification also needs funding-cost coverage. No likelihood claim is made until real calibrated samples exist.
- **Mission health:** exchange clock drift, market-data rate-limit breaker state, depth freshness thresholds, and extension metrics are not wired into the desktop fusion inputs. Their absence yields `NO-TRADE`; profile threshold values and validation remain future review gates.
- **External intelligence:** authorized Telegram/X/Reddit credentials and maintained SDK/API adapters, licensed on-chain/whale entitlements/adapters, and a selected second Spot venue/API are not configured. No fake feed was substituted. There is also no LLM provider/SDK in this build.
- **Execution protection:** no venue reconciliation adapter, isolated Futures-Testnet protection adapter, exchange-side stop/target implementation, emergency flatten path, or real failure alert transport exists. The new contracts do not authorize a connection.
- **Operator workflow:** no desktop Approve/Edit/Reject controls or connected paper order workflow were added. There is no native operator identity/session binding; the approval API records the supplied operator identifier.
- **Release proof:** the prior Phase 6 8-hour idle soak, 14-day paper soak, Windows 10/11 VM MSI install/upgrade/uninstall test, WiX build, and signing-certificate gates remain open.

**Canary verdict: HOLD** for the 14-day paper-soak exit criteria until supervised runtime evidence is collected. **NO-GO for live mainnet.** `LIVE_TRADING_ENABLED` resolves to `false` in the verified environment; Testnet is disabled; no authenticated live-order adapter or live mainnet connection was added.
