# Known limitations

## Trading and data
- SAKTRIX remains paper-only. The opt-in Spot Testnet UI can make signed read-only account requests; it has no order submission/cancel path, approval queue, or live mainnet connection.
- The Markets refresh manually ranks up to 10 active USDT Spot symbols after 24-hour quote-volume, spread, and 30-day daily-history checks. It is not a pump predictor or profitability signal, refreshes are not automatic, and it does not broaden the separate execution symbol allowlist.
- Social, licensed on-chain/whale, and second Spot-venue adapters are unconfigured. No synthetic evidence is generated.
- The legacy backtest and live signal engine have tested, documented behavioral differences; backtest metrics are not a live-parity claim.
- Public-feed reconnect and recovery paths have deterministic tests, but a real prolonged disconnect/reconnect cycle has not been run as release evidence.
- Monitor exits are alerts only. Trailing and maximum-hold alerts are opt-in and do not submit orders.
- Phase 7 fusion is fail-closed: scalping/intraday profiles remain unvalidated and locked. Desktop inputs now include measured public-server clock drift, observed REST 418/429 rate-limit state, and signed price-vs-EMA20 extension when available; missing/expired health samples remain unavailable, and mission thresholds remain unset.
- No LLM SDK/provider is configured. The dual-tier interfaces are read-only narrative seams with deterministic fallback; prompt-text sanitization is defense-in-depth, not a universal injection detector.
- Paper order approval/TTL/drift requirements are enforced at `OrderManager`, but the desktop has no approval queue, Approve/Edit Size-Stop/Reject controls, or connected order-creation workflow. The approval API remains unwired; no order action is implied by a ranked opportunity.
- Venue reconciliation consumes explicit snapshots only; there is no venue order adapter. Exchange-side stop/target, emergency flatten, and alert-on-failure remain an unimplemented isolated-Futures-Testnet contract.
- Calibration storage is append-only, but no real calibration observations are present by default. Likelihood remains unestimated (`n=0`) until observed BACKTEST/PAPER/TESTNET outcomes are persisted. Calibration statistics are not profit guarantees.
- There is no completed three-month paper/Testnet evidence set or out-of-sample fee/slippage proof. Any future Futures qualification also requires funding-cost coverage; no Futures path is enabled.

## Desktop and release
- A 60-second headless idle measurement is documented in `docs/architecture.md`; it is one diagnostic sample, not proof of long-run reliability. No pre-optimization performance baseline was recorded.
- The headless 1366x768 and simulated 150% scaling fixture is not a substitute for manual visual checks on Windows 11 hardware, mixed-DPI displays, keyboard-only navigation, and screen readers.
- The Windows per-user MSI has passed WiX ICE validation, but laptop-based installer lifecycle checks remain outstanding. VM validation is intentionally omitted per user request; same-laptop tests provide less environment isolation and do not establish clean-machine compatibility.
- A trusted signed binary is not available. The release script requires `signtool.exe` and a valid code-signing certificate installed in the current user's store.
- Extended-run behavior and strategy profitability are unverified; no performance or profit claim is made.
- Exception telemetry is now installed for UI/thread hooks, tracked Futures, and the desktop/smoke asyncio loops. Only sessions whose `paper_soak_started` marker records active coverage can support a zero-exception claim; old sessions remain unverifiable.
- `pip-audit` produces a dependency SBOM from the build environment; the local application package may be omitted by the audit service if it is unpublished. Audit the clean locked release environment and review the manifest before distribution.

## Visuals and research
- The chart is native Qt and does not use a commercial TradingView redistribution.
- Not every indicator is rendered in a separate chart pane.
- Never infer profitability from a connected market feed. Exchange minimum-notional and filter requirements apply to simulated paper orders as well.
