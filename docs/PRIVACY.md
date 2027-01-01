# SAKTRIX privacy and network-data notice

SAKTRIX is a local-first desktop application. It does not provide a hosted user account, sell user data, or include advertising or analytics uploads.

## Network connections

When the application starts and when the operator uses its refresh controls, SAKTRIX requests public market data from Binance Spot and retrieves configured RSS headlines from the Federal Reserve, SEC, and Cointelegraph. Those services receive ordinary network request metadata, such as the device IP address, requested public market symbols, and feed URLs. SAKTRIX does not send local portfolio records, paper trades, settings, or application logs to these public-data providers.

The optional Binance Spot Testnet account check is off unless the operator enables it in Settings. API credentials are stored in the signed-in Windows user's Credential Manager. Only after the operator explicitly selects the account connection check does SAKTRIX send the Testnet API key and a signed read-only account request to Binance Spot Testnet. It does not send these credentials to Binance Mainnet or another provider. This feature does not place or cancel orders.

## Local data

Paper ledgers, market and intelligence databases, audit records, settings, and logs are stored locally under `%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX`. The per-user installer creates the application shortcut and installation registry entries. Uninstalling the application is designed to preserve local user data.

## Operator choices

Public market data and configured RSS retrieval are part of the workstation's research functionality and use fixed provider endpoints. The operator can keep the optional Testnet credential check disabled and remove stored Testnet credentials from Settings. For more information about supported behavior and limitations, see the [user guide](USER_GUIDE.md) and [known limitations](KNOWN_LIMITATIONS.md).

## Contact and source

For privacy questions or requests, contact the project maintainer through [GitHub Issues](https://github.com/sakhakotdigitallabs/SAKTRIX/issues). Source code and release status are published at [sakhakotdigitallabs/SAKTRIX](https://github.com/sakhakotdigitallabs/SAKTRIX).
