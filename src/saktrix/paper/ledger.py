from __future__ import annotations

import json
import time
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path

from ..decimal_boundary import to_decimal
from ..user_data import user_data_path


class Ledger:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = (
            Path(path) if path is not None else user_data_path("data/paper_ledger.jsonl")
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.seen_ids: set[str] = set()
        self._load_ids()

    def _load_ids(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                record = json.loads(line)
                transaction_id = record.get("transaction_id")
                if transaction_id:
                    self.seen_ids.add(str(transaction_id))

    def append(self, transaction_id: str, event_type: str, timestamp_ms: int, **values: object) -> bool:
        if not transaction_id.strip() or not event_type.strip():
            raise ValueError("Ledger transaction ID and event type are required")
        if (
            not isinstance(timestamp_ms, int)
            or isinstance(timestamp_ms, bool)
            or timestamp_ms < 0
        ):
            raise ValueError("Ledger timestamp must be a non-negative integer")
        normalized_values = dict(values)
        for field in (
            "quantity",
            "price",
            "gross_notional",
            "fee",
            "slippage",
            "spread_cost",
            "realized_pnl",
        ):
            if field not in normalized_values:
                continue
            number = to_decimal(
                normalized_values[field],
                name=field,
                allow_zero=field in {"fee", "slippage", "spread_cost"},
                allow_negative=field == "realized_pnl",
            )
            normalized_values[field] = str(number)
        if transaction_id in self.seen_ids:
            return False
        record: dict[str, object] = {
            "transaction_id": transaction_id,
            "event_type": event_type,
            "timestamp_ms": timestamp_ms,
            "recorded_at_ms": int(time.time() * 1000),
            "simulation": True,
        }
        record.update(self._json_values(normalized_values))
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
        self.seen_ids.add(transaction_id)
        return True

    @staticmethod
    def _json_values(values: Mapping[str, object]) -> dict[str, object]:
        output: dict[str, object] = {}
        for key, value in values.items():
            if isinstance(value, Decimal):
                output[key] = str(value)
            elif isinstance(value, (list, tuple)):
                output[key] = [str(item) if isinstance(item, Decimal) else item for item in value]
            else:
                output[key] = value
        return output

    def records(self) -> list[dict[str, object]]:
        records: list[dict[str, object]] = []
        if not self.path.exists():
            return records
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    records.append(json.loads(line))
        return records

    def replay_balance(self, initial_balance: Decimal = Decimal(1)) -> Decimal:
        balance = to_decimal(
            initial_balance,
            name="initial balance",
            allow_zero=False,
        )
        seen: set[str] = set()
        for record in self.records():
            transaction_id = str(record.get("transaction_id", ""))
            if transaction_id in seen:
                continue
            seen.add(transaction_id)
            event_type = str(record.get("event_type", ""))
            if event_type == "BUY_FILL":
                gross = to_decimal(
                    str(record["gross_notional"]),
                    name="recovered gross notional",
                )
                fee = to_decimal(str(record["fee"]), name="recovered fee")
                balance -= gross + fee
            elif event_type == "SELL_FILL":
                gross = to_decimal(
                    str(record["gross_notional"]),
                    name="recovered gross notional",
                )
                fee = to_decimal(str(record["fee"]), name="recovered fee")
                balance += gross - fee
        return balance
