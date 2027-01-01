# SAKTRIX Desktop — Binance Spot research workstation

## What this build does
- Native Windows desktop UI using PySide6.
- Binance public Spot market data with candle history, aggregate trades, best bid/ask and top-20 displayed depth. Markets offers a manual filtered top-10 USDT universe refresh.
- Global Intelligence section for source-linked RSS news, macro headlines, Spot order flow, provider status and explicit unavailable whale/on-chain providers.
- Append-only local SQLite journal for ingested intelligence evidence.
- Deterministic long-only research and isolated paper-trading modules.
- Displays last price, candle direction/change and feed connection state.
- Includes plain-language Learn and safe Settings screens.
- No API keys required for public market data.
- An opt-in Spot Testnet settings panel can securely store Testnet credentials and check signed read-only account access; no order action is available.
- No exchange order submission, transfers, withdrawals or live trading.
- Live trading is disabled by default. This build has no authenticated live-order adapter or live mainnet order connection.
- Durable paper ledger, execution, market, intelligence, audit, and log files are stored per user under `%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX`; legacy working-directory files are copied on first use and retained at their original location.

## Install on Windows
Install Python 3.11 or newer. Extract the ZIP, open PowerShell in this folder:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
pytest -q
saktrix
```

## Build a Windows per-user MSI

Install WiX Toolset v4 or newer and use a clean 64-bit Python 3.11 build environment from the hash-pinned `requirements-win-py311.lock`. The normal build requires a trusted code-signing certificate and SignTool; it signs both the application executable and MSI and creates a CycloneDX dependency SBOM, SHA-256 files, and release manifest.

```powershell
# Build a signed release using a trusted certificate in the current user's certificate store:
.\scripts\build_windows_release.ps1 -Sign -CertificateThumbprint YOUR_CERTIFICATE_THUMBPRINT
```

The MSI targets Windows x64 and per-user installation. No signed release is included in this repository.

### Unsigned prerelease preparation

The GitHub Actions workflow runs tests and produces a conspicuously labeled unsigned prerelease only for a pushed tag matching `v<VERSION>-unsigned.<number>` (for example `v0.8.0-unsigned.1`). The release title, MSI filename, and release notes explicitly say **UNSIGNED PRE-RELEASE**. This workflow does not claim SignPath affiliation or create a signed release.

For a local preparation build, pass a new or empty dedicated output directory. This mode skips Authenticode signing only; it does not change the default build refusal or enable live trading:

```powershell
.\scripts\build_windows_release.ps1 -PrepareForSignPath `
  -OutputDirectory .\releases\unsigned-prerelease
```

Do not install or distribute this unsigned artifact as a production release. The release manifest must report both the executable and MSI as unsigned.

## License and signing status

The source is licensed under Apache-2.0. The public source repository is [sakhakotdigitallabs/SAKTRIX](https://github.com/sakhakotdigitallabs/SAKTRIX). No SignPath Foundation subscription or signed release is currently available. Any open-source signing application is subject to project review and acceptance; do not treat this project as affiliated with SignPath or its Foundation before acceptance.

### Code signing policy

SAKTRIX is not currently signed by SignPath. If SignPath Foundation accepts the project, the proposed service description will be: “Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org).” Every signing request will require human approval; no automated workflow may bypass that approval.

- Authors and committers: [@sakhakotdigitallabs](https://github.com/sakhakotdigitallabs), the repository owner.
- Reviewers: the repository maintainer reviews and must approve pull requests from non-committers before merge.
- Signing approver: [@sakhakotdigitallabs](https://github.com/sakhakotdigitallabs), responsible for release validation and any manual signing approval.
- Privacy: see the [privacy and network-data notice](docs/PRIVACY.md). SAKTRIX does not upload local ledgers, settings, or logs. Network connections and the optional, explicitly requested Testnet account check are described there.

This is a single-maintainer project; the same account currently holds the author, reviewer, and approver responsibilities. No independent review or signing approval is implied.

See the [privacy and network-data notice](docs/PRIVACY.md) and [release checklist](docs/RELEASE_CHECKLIST.md) before installing or distributing a build.

## Important production status
This is a paper-only research workstation, not production-ready live trading software. External social, licensed on-chain/whale, and second-venue integrations remain unconfigured unless real authorized adapters and credentials are supplied. The tested backtest and live signal paths have documented differences; backtest results are not live parity evidence. Extended-run reliability and profitability are unverified; laptop-based installer lifecycle testing and a trusted signed release are not yet complete. VM validation is intentionally omitted, so laptop tests do not establish clean-machine compatibility.

See the [user guide](docs/USER_GUIDE.md), [developer guide](docs/DEVELOPER_README.md), [release checklist](docs/RELEASE_CHECKLIST.md), [security notes](docs/security.md), and [known limitations](docs/KNOWN_LIMITATIONS.md).


## 0.4 chart milestone
- Native OHLC candlestick chart with 1m, 15m, 1h and 4h REST history.
- Default BTC/USDT and ETH/USDT watchlist, with manual selection of up to 10 active, liquid USDT Spot markets having verified 30-day daily history.
- Public Binance kline, aggregate-trade and book-ticker WebSocket streams.
- EMA 20/50/200, RSI 14, ATR 14, VWAP and volume-average calculations.
- Five beginner-first sections: Home, Markets, Charts, Learn and Settings.
- Local paper portfolio and append-only JSON-lines transaction ledger.
- No account credentials, order placement or live-trading endpoint.
- Persistent SQLite candle history and corruption quarantine.
- Interactive chart wheel zoom, drag pan, crosshair and reset.
- Ticker spread, 24-hour change and quote-volume analytics.

## Release 0.75 Global Intelligence
- Binance public executed-flow and top-20 displayed-depth analytics.
- Federal Reserve, optional SEC, and Cointelegraph published RSS ingestion.
- Source tiers, UTC timestamps, cross-source headline deduplication and local append-only event storage.
- Explicit unavailable states for unsupported paid and on-chain providers.
- No whale-intent inference, no live orders and no changes to the deterministic strategy risk authority.
