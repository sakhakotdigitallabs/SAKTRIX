# Global Intelligence architecture and limitations

Release 0.75 adds an explainable public-data research layer to the existing SAKTRIX 0.8.0 app. Binance Spot remains the only exchange market source. Strategy/risk and paper-trading modules are retained and remain separate. There are no authenticated exchange, order, transfer, withdrawal, margin or futures calls.

## Provider and access matrix

| Source | Current documented access | SAKTRIX status |
| --- | --- | --- |
| Binance Spot public market data | Official [REST API](https://raw.githubusercontent.com/binance/binance-spot-api-docs/master/rest-api.md) and [WebSocket streams](https://raw.githubusercontent.com/binance/binance-spot-api-docs/master/web-socket-streams.md). Public `GET /api/v3/aggTrades`, `GET /api/v3/depth`, `@aggTrade`, `@bookTicker` and `@depth20@100ms` are used. | Implemented; no API key or trading method. Existing runtime feed health is separate from connector readiness. |
| Federal Reserve | Official [RSS directory](https://www.federalreserve.gov/feeds/feeds.htm) lists `https://www.federalreserve.gov/feeds/press_all.xml`. | Polled every 15 minutes while the app's feed worker is running. Headlines remain linked to the source. |
| SEC | Official [press-release RSS](https://www.sec.gov/news/pressreleases.rss). | Polled only when `SAKTRIX_SEC_USER_AGENT` is set. SEC connectivity/availability is surfaced; the user must provide an appropriate contact-bearing User-Agent. |
| Cointelegraph | Publisher's [RSS feed](https://cointelegraph.com/rss) is available. | RSS only; headline/summary/source URL are kept locally. No page scraping. Commercial redistribution terms are not certified here. |
| Glassnode | Official documentation: [Glassnode docs](https://docs.glassnode.com/). Documentation access was blocked during this review; no endpoint or terms are assumed. | Unavailable: no adapter; the code does not send credentials or requests. |
| CryptoQuant | Official [API docs](https://docs.cryptoquant.com/) document `https://api.cryptoquant.com/v1/` and bearer/API-key authentication. | Unavailable: no adapter or credential; endpoint payloads/plan entitlements have not been integrated. |
| Nansen | Official [API docs](https://docs.nansen.ai/api/) and [address-transactions endpoint](https://docs.nansen.ai/api/profiler/address-transactions.md) document API-key authentication. | Unavailable: no adapter or credential; no paid request is made. |
| CoinGlass | Official [authentication docs](https://docs.coinglass.com/reference/authentication.md) require `CG-API-KEY`; plan permissions apply. | Unavailable: no adapter, key or plan. |
| CoinDesk | Official [developer API documentation](https://developers.coindesk.com/documentation) describes API data products. | Unavailable: no configured API credentials/entitlement adapter. No endpoint is guessed. |
| Reuters | Reuters/LSEG content is licensed/entitlement based; see [LSEG developer catalog](https://developers.lseg.com/en/api-catalog). | Unavailable: no licensed feed/API entitlement or integration. |
| Other regulators | No other regulator-specific feed is configured. | Unavailable until an official published feed/API and usage terms are reviewed. |

The provider-health screen distinguishes connector readiness from confirmed network health. A public endpoint that is reachable in documentation is not represented as connected until a successful fetch is observed.

## Data flow

1. The existing Binance stream emits candle, aggregate-trade, best-bid/ask and top-20 partial-depth events.
2. Trade analysis uses aggregate-trade ID for deduplication and Binance's buyer-is-maker flag: maker-buyer means aggressive seller; otherwise aggressive buyer. Base quantity × price gives USDT quote volume for BTCUSDT/ETHUSDT.
3. A rolling five-minute monotonic-time window maintains buyer/seller quote totals incrementally and computes `(buyer - seller) / total` without rescanning the bounded event buffer for each snapshot. Zero volume yields unavailable, not zero.
4. The partial-depth snapshot totals price × quantity across received bid and ask levels and computes `(bid quote depth - ask quote depth) / total`. This is displayed liquidity, not execution. It does not reconstruct a sequence-correct full book or prove spoofing.
5. RSS polling requests only configured feed URLs, disallows redirects, caps decoded response bytes, accepts only HTTPS links on the source's host, normalizes publication time to UTC, and retains source link/headline/category/summary. Article pages are never fetched.
6. The SQLite journal at `<per-user-data-root>/data/saktrix-intelligence.db` stores source-linked article records and qualifying live evidence. It uses WAL, `synchronous=FULL`, unique event IDs, transactions and triggers rejecting update/delete. The UI and async ingestion worker use separate connections. SQLite backup is available through `IntelligenceStore.backup()` or the user-data backup command.
7. Binance executed-flow evidence is considered only with at least 10 trades in the rolling window, at least 10% absolute quote-volume imbalance, consistent computed totals, and a latest trade no older than the rolling window plus 30 seconds. A deterministic ID limits persistence to one snapshot per symbol per 60-second bucket; repeated overlapping windows are not treated as independent evidence.
8. Market-direction evidence is derived only from the existing deterministic regime classifier on a completed 15-minute candle and requires a result no older than 15 minutes. Insufficient, stale, or unclassified states remain unavailable; this does not change the strategy or risk authority.
9. The live Overview refreshes once per second and shows source attribution and event age. Fusion applies a 15-minute general freshness cap and a stricter flow-specific limit of the rolling window plus 30 seconds. It uses only the latest valid observation from each source/category/asset set, while independent opposing sources remain visible as conflicts. Headlines and displayed depth are not converted into directional evidence.

## Whale and exchange-flow methodology

`TransferObservation` requires chain, asset, transaction hash, block/observation times, quantity, optional estimated USD value, source and source-confidence. Wallet labels require their own source, entity and confidence provenance. Without both labels, classification is unknown. Classification distinguishes wallet-to-wallet, exchange deposit, exchange withdrawal, same-entity internal exchange transfer and unknown.

Deposit/withdrawal quantity summaries reject mixed chain/asset input so BTC and ETH units are never added together. An exchange deposit is a transfer classification only; it never means a confirmed sale. No threshold alerts or real BTC/ETH chain feed are active in this release.

## News, source quality and impact

Tier 1 means official exchange/government/regulator or primary records; Tier 2 documented market-data providers; Tier 3 established news organizations; Tier 4 commentary. Implemented RSS records retain source/tier and original link. Exact normalized URLs and highly similar cross-source headlines are marked as duplicates. Keyword event classes are descriptive only. No headline is treated as an independent article summary, a market-impact forecast or a trade instruction.

SEC requests require `SAKTRIX_SEC_USER_AGENT` configured by the operator. The SEC source is not polled if it is absent. Vendor API keys are never copied into code or logs; optional paid-provider health checks disclose that adapters are unimplemented.

## Evidence and opportunity scoring

The scoring library takes only explicit directional evidence (`direction` -1/0/+1, optional 0-1 `strength`), source tier and event time. For each category it first selects the latest valid observation per source and asset set, then averages `direction × strength × tier_weight` for non-duplicate, non-contradicted items no older than the configured limit (default 900 seconds). Tier weights are 1.00, 0.80, 0.60 and 0.25. Category labels use ±0.20; overall descriptive alignment is the average of available category scores × 100 and uses ±25. Opposing independent sources for the same category and asset are surfaced as conflict. Repeated rolling snapshots from one source are not independent votes. It is not a probability of profit or authorization.

Opportunity candidates require current price, existing strategy/technical confirmation, market regime, whale/order-flow/news context, spread, liquidity, entry, invalidation, stop/target, cost, reward/risk, citations, age, positive research-alignment score and deterministic risk approval. Stale/incomplete/unapproved candidates are rejected. Ranking is by the explicit research-alignment score, not a guarantee or auto-entry.

## Agent and security boundaries

Seven typed research roles report their source IDs and limitations. They are deterministic message boundaries, not autonomous LLMs; they cannot write risk settings or submit orders. External feed content is untrusted and never interpreted as instructions. UI displays it as plain text/table cells. No vendor responses, wallet labels, event impacts or provider status are fabricated.

The local event store is append-only at the application database level, not cryptographically tamper-proof against a user who can edit/delete the SQLite file. Back up the database while the app is closed or use the SQLite backup API; restore a verified backup if integrity checks fail. No provider/API-key values are persisted.

## Commercial, copyright and operational limits

Public RSS availability does not automatically grant commercial republication rights. SAKTRIX stores a limited headline/summary and original URL for local research, but a production/commercial distribution must review each publisher's current feed and content license. Vendor API plans, regional access, rate limits, retention and redistribution rights must be confirmed before activating any paid connector. This milestone is not production-ready financial advice or execution software.
