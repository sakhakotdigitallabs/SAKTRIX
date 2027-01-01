from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from time import time_ns

from ..decimal_boundary import to_decimal
from .ledger import Ledger


@dataclass
class PaperPosition:
    symbol: str
    quantity: Decimal
    average_entry: Decimal
    stop: Decimal | None = None
    target: Decimal | None = None
    accumulated_fee: Decimal = Decimal(0)
    opened_at_ms: int | None = None


class PaperPortfolio:
    def __init__(
        self,
        ledger_path: str | Path | None = None,
        balance: Decimal | float | str = Decimal(1),
    ) -> None:
        self.initial_equity = to_decimal(
            balance,
            name="initial balance",
            allow_zero=False,
        )
        self.available_usdt = self.initial_equity
        self.assets: dict[str, Decimal] = {}
        self.positions: dict[str, PaperPosition] = {}
        self.realized_pnl = Decimal(0)
        self.accumulated_fee = Decimal(0)
        self.closed_trades: list[dict[str, object]] = []
        self.ledger = Ledger(ledger_path)
        self.recovered_from_ledger = False
        self._recover()

    @property
    def usdt(self) -> float:
        return float(self.available_usdt)

    @usdt.setter
    def usdt(self, value: Decimal | float) -> None:
        self.available_usdt = to_decimal(value, name="USDT balance")

    def buy(
        self,
        symbol: str,
        quantity: float | Decimal,
        price: float | Decimal,
        fee_rate: float | Decimal = 0.001,
        minimum_notional: float | Decimal = 5.0,
        minimum_quantity: float | Decimal = 0.00001,
    ) -> tuple[bool, str]:
        try:
            quantity_decimal = to_decimal(
                quantity,
                name="quantity",
                allow_zero=False,
            )
            price_decimal = to_decimal(price, name="price", allow_zero=False)
            fee_decimal = to_decimal(fee_rate, name="fee_rate")
            minimum_notional_decimal = to_decimal(
                minimum_notional,
                name="minimum_notional",
            )
            minimum_quantity_decimal = to_decimal(
                minimum_quantity,
                name="minimum_quantity",
            )
        except (TypeError, ValueError) as exc:
            return False, f"Rejected: invalid financial input ({exc})."
        if not symbol.strip():
            return False, "Rejected: symbol is required."
        notional = quantity_decimal * price_decimal
        if notional < minimum_notional_decimal:
            return False, f"Rejected: notional {notional:.8f} USDT is below the configured minimum {minimum_notional_decimal:.8f} USDT."
        if quantity_decimal < minimum_quantity_decimal:
            return False, f"Rejected: quantity {quantity_decimal:.8f} is below the configured minimum {minimum_quantity_decimal:.8f}."
        fee = notional * fee_decimal
        transaction_id = f"legacy-buy-{id(self)}-{len(self.ledger.records())}"
        accepted = self.apply_buy_fill(
            transaction_id,
            time_ns() // 1_000_000,
            symbol,
            quantity_decimal,
            price_decimal,
            fee,
        )
        if not accepted:
            return False, "Rejected: the simulated USDT balance is insufficient."
        return True, "Paper buy accepted."

    def _recover(self) -> None:
        records = self.ledger.records()
        if not records:
            return
        seen: set[str] = set()
        replay_available = self.initial_equity
        replay_positions: dict[str, PaperPosition] = {}
        replay_assets: dict[str, Decimal] = {}
        realized = Decimal(0)
        fees = Decimal(0)
        closed: list[dict[str, object]] = []
        for record in records:
            transaction_id = str(record.get("transaction_id", ""))
            if transaction_id in seen:
                continue
            seen.add(transaction_id)
            event = str(record.get("event_type", ""))
            if event not in ("BUY_FILL", "SELL_FILL"):
                continue
            symbol = str(record["symbol"])
            quantity = to_decimal(
                str(record["quantity"]),
                name="recovered quantity",
                allow_zero=False,
            )
            price = to_decimal(
                str(record["price"]),
                name="recovered price",
                allow_zero=False,
            )
            gross = to_decimal(
                str(record["gross_notional"]),
                name="recovered gross notional",
            )
            fee = to_decimal(str(record["fee"]), name="recovered fee")
            slippage = to_decimal(
                str(record.get("slippage", "0")),
                name="recovered slippage",
            )
            spread = to_decimal(
                str(record.get("spread_cost", "0")),
                name="recovered spread cost",
            )
            fees += fee
            if event == "BUY_FILL":
                replay_available -= gross + fee
                position = replay_positions.get(symbol)
                if position is None:
                    timestamp_ms = record.get("timestamp_ms")
                    replay_positions[symbol] = PaperPosition(
                        symbol,
                        quantity,
                        price,
                        accumulated_fee=fee,
                        opened_at_ms=(
                            timestamp_ms
                            if isinstance(timestamp_ms, int)
                            and not isinstance(timestamp_ms, bool)
                            else None
                        ),
                    )
                else:
                    total = position.quantity + quantity
                    position.average_entry = (
                        position.average_entry * position.quantity + gross
                    ) / total
                    position.quantity = total
                    position.accumulated_fee += fee
                replay_assets[symbol] = replay_assets.get(symbol, Decimal(0)) + quantity
            else:
                position = replay_positions.get(symbol)
                if position is None:
                    continue
                replay_available += gross - fee
                pnl = to_decimal(
                    str(record.get(
                        "realized_pnl",
                        (price - position.average_entry) * quantity
                        - fee - slippage - spread,
                    )),
                    name="recovered realized PnL",
                    allow_negative=True,
                )
                realized += pnl
                position.quantity -= quantity
                position.accumulated_fee += fee
                replay_assets[symbol] = replay_assets.get(symbol, Decimal(0)) - quantity
                if position.quantity == 0:
                    replay_positions.pop(symbol, None)
                    replay_assets.pop(symbol, None)
                closed.append(record)
        self.available_usdt = replay_available
        self.positions = replay_positions
        self.assets = replay_assets
        self.realized_pnl = realized
        self.accumulated_fee = fees
        self.closed_trades = closed
        self.recovered_from_ledger = True

    def apply_buy_fill(
        self,
        transaction_id: str,
        timestamp_ms: int,
        symbol: str,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal,
        slippage: Decimal = Decimal(0),
        spread_cost: Decimal = Decimal(0),
    ) -> bool:
        if not transaction_id.strip() or not symbol.strip():
            raise ValueError("Fill requires a transaction ID and symbol")
        if (
            not isinstance(timestamp_ms, int)
            or isinstance(timestamp_ms, bool)
            or timestamp_ms < 0
        ):
            raise ValueError("Fill timestamp must be a non-negative integer")
        quantity = to_decimal(quantity, name="quantity", allow_zero=False)
        price = to_decimal(price, name="price", allow_zero=False)
        fee = to_decimal(fee, name="fee")
        slippage = to_decimal(slippage, name="slippage")
        spread_cost = to_decimal(spread_cost, name="spread_cost")
        gross = quantity * price
        if gross + fee > self.available_usdt:
            return False
        if not self.ledger.append(
            transaction_id,
            "BUY_FILL",
            timestamp_ms,
            symbol=symbol,
            quantity=quantity,
            price=price,
            gross_notional=gross,
            fee=fee,
            slippage=slippage,
            spread_cost=spread_cost,
            simulation=True,
        ):
            return False
        self.available_usdt -= gross + fee
        position = self.positions.get(symbol)
        if position is None:
            self.positions[symbol] = PaperPosition(
                symbol,
                quantity,
                price,
                accumulated_fee=fee,
                opened_at_ms=timestamp_ms,
            )
        else:
            total_quantity = position.quantity + quantity
            position.average_entry = (
                position.average_entry * position.quantity + gross
            ) / total_quantity
            position.quantity = total_quantity
            position.accumulated_fee += fee
        self.assets[symbol] = self.assets.get(symbol, Decimal(0)) + quantity
        self.accumulated_fee += fee
        return True

    def apply_sell_fill(
        self,
        transaction_id: str,
        timestamp_ms: int,
        symbol: str,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal,
        slippage: Decimal = Decimal(0),
        spread_cost: Decimal = Decimal(0),
    ) -> bool:
        if not transaction_id.strip() or not symbol.strip():
            raise ValueError("Fill requires a transaction ID and symbol")
        if (
            not isinstance(timestamp_ms, int)
            or isinstance(timestamp_ms, bool)
            or timestamp_ms < 0
        ):
            raise ValueError("Fill timestamp must be a non-negative integer")
        quantity = to_decimal(quantity, name="quantity", allow_zero=False)
        price = to_decimal(price, name="price", allow_zero=False)
        fee = to_decimal(fee, name="fee")
        slippage = to_decimal(slippage, name="slippage")
        spread_cost = to_decimal(spread_cost, name="spread_cost")
        position = self.positions.get(symbol)
        if position is None or quantity > position.quantity:
            return False
        gross = quantity * price
        pnl = (price - position.average_entry) * quantity - fee - slippage - spread_cost
        if not self.ledger.append(
            transaction_id,
            "SELL_FILL",
            timestamp_ms,
            symbol=symbol,
            quantity=quantity,
            price=price,
            gross_notional=gross,
            fee=fee,
            slippage=slippage,
            spread_cost=spread_cost,
            realized_pnl=pnl,
            simulation=True,
        ):
            return False
        self.available_usdt += gross - fee
        position.quantity -= quantity
        position.accumulated_fee += fee
        self.assets[symbol] = self.assets.get(symbol, Decimal(0)) - quantity
        self.realized_pnl += pnl
        self.accumulated_fee += fee
        if position.quantity == 0:
            del self.positions[symbol]
            self.assets.pop(symbol, None)
        self.closed_trades.append({
            "transaction_id": transaction_id,
            "timestamp_ms": timestamp_ms,
            "symbol": symbol,
            "quantity": str(quantity),
            "exit_price": str(price),
            "realized_pnl": str(pnl),
        })
        return True

    def unrealized_pnl(self, prices: dict[str, Decimal] | dict[str, float]) -> Decimal:
        total = Decimal(0)
        for symbol, position in self.positions.items():
            market = prices.get(symbol)
            if market is None:
                continue
            current = to_decimal(market, name=f"{symbol} market price", allow_zero=False)
            total += (current - position.average_entry) * position.quantity
        return total

    def account_value(self, prices: dict[str, Decimal] | dict[str, float]) -> Decimal:
        asset_value = Decimal(0)
        for symbol, position in self.positions.items():
            market = prices.get(symbol)
            if market is not None:
                current = to_decimal(market, name=f"{symbol} market price", allow_zero=False)
                asset_value += position.quantity * current
        return self.available_usdt + asset_value

    def verify_ledger(self) -> tuple[bool, str]:
        replayed = self.ledger.replay_balance(self.initial_equity)
        if replayed != self.available_usdt:
            return False, (
                f"Ledger inconsistency: replayed USDT {replayed} "
                f"does not match portfolio {self.available_usdt}"
            )
        return True, "Ledger replay is consistent."

    def reconcile(self) -> tuple[bool, str]:
        if any(position.quantity <= 0 for position in self.positions.values()):
            return False, "A zero or negative open position was detected."
        if self.available_usdt < 0:
            return False, "Available USDT is negative."
        return self.verify_ledger()
