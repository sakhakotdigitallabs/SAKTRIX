# Paper portfolio recovery

The paper ledger is append-only JSON Lines under `<per-user-data-root>/data/paper_ledger.jsonl`; on Windows the root is `%LOCALAPPDATA%\Sakhakot Digital Labs\SAKTRIX`. Legacy working-directory ledgers are copied on first use and retained at their original location.

At startup:
1. Existing ledger records are loaded.
2. Duplicate transaction IDs are ignored.
3. Buy and sell fills reconstruct available USDT and open positions.
4. Available USDT is compared to ledger replay.
5. Mismatches are recorded as recovery inconsistencies and the portfolio is not silently repaired.

No live account snapshot is trusted for paper recovery. A snapshot is informational only; financial balances are derived from accepted ledger transactions.
