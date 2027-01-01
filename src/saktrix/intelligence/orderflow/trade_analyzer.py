from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class TradePrint:
    symbol: str
    trade_id: int
    price: Decimal
    quantity: Decimal
    trade_time_ms: int
    buyer_is_maker: bool

    @property
    def aggressor(self) -> str:
        return "seller" if self.buyer_is_maker else "buyer"

    @property
    def quote_quantity(self) -> Decimal:
        return self.price * self.quantity


@dataclass(frozen=True)
class TradeFlow:
    buyer_quote_volume: Decimal
    seller_quote_volume: Decimal
    imbalance: Decimal | None
    trade_count: int
    window_seconds: int
    latest_trade_time_ms: int | None = None


def parse_aggregate_trade(event: dict[str, object]) -> TradePrint:
    try:
        symbol = str(event["s"]).upper()
        trade_id = int(str(event["a"]))
        price = Decimal(str(event["p"]))
        quantity = Decimal(str(event["q"]))
        trade_time = int(str(event["T"]))
        buyer_is_maker = event["m"]
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError("Malformed Binance aggregate-trade event") from exc
    if (
        not symbol
        or not price.is_finite()
        or not quantity.is_finite()
        or price <= 0
        or quantity <= 0
        or trade_time < 0
        or not isinstance(buyer_is_maker, bool)
    ):
        raise ValueError("Invalid Binance aggregate-trade values")
    return TradePrint(symbol, trade_id, price, quantity, trade_time, buyer_is_maker)


class TradeFlowWindow:
    def __init__(self, window_seconds: int = 300, maximum_events: int = 20_000) -> None:
        if window_seconds <= 0 or maximum_events <= 0:
            raise ValueError("Trade-flow limits must be positive")
        self.window_seconds = window_seconds
        self.maximum_events = maximum_events
        self._trades: dict[str, deque[tuple[float, TradePrint]]] = {}
        self._seen_ids: dict[str, set[int]] = {}
        self._buyer_quote_volume: dict[str, Decimal] = {}
        self._seller_quote_volume: dict[str, Decimal] = {}
        self._latest_trade_time_ms: dict[str, int | None] = {}

    def add(self, trade: TradePrint, received_at: float | None = None) -> bool:
        now = time.monotonic() if received_at is None else received_at
        if not math.isfinite(now) or now < 0:
            raise ValueError("Trade receive time must be a finite non-negative monotonic value")
        symbol = trade.symbol.upper()
        seen = self._seen_ids.setdefault(symbol, set())
        if trade.trade_id in seen:
            return False
        queue = self._trades.setdefault(symbol, deque())
        seen.add(trade.trade_id)
        queue.append((now, trade))
        if trade.aggressor == "buyer":
            self._buyer_quote_volume[symbol] = (
                self._buyer_quote_volume.get(symbol, Decimal(0)) + trade.quote_quantity
            )
        else:
            self._seller_quote_volume[symbol] = (
                self._seller_quote_volume.get(symbol, Decimal(0)) + trade.quote_quantity
            )
        latest = self._latest_trade_time_ms.get(symbol)
        self._latest_trade_time_ms[symbol] = (
            trade.trade_time_ms if latest is None else max(latest, trade.trade_time_ms)
        )
        self._prune(symbol, now)
        return True

    def snapshot(self, symbol: str, now: float | None = None) -> TradeFlow:
        current = time.monotonic() if now is None else now
        normalized_symbol = symbol.upper()
        self._prune(normalized_symbol, current)
        queue = self._trades.get(normalized_symbol, ())
        buyers = self._buyer_quote_volume.get(normalized_symbol, Decimal(0))
        sellers = self._seller_quote_volume.get(normalized_symbol, Decimal(0))
        total = buyers + sellers
        imbalance = (buyers - sellers) / total if total else None
        return TradeFlow(
            buyers,
            sellers,
            imbalance,
            len(queue),
            self.window_seconds,
            self._latest_trade_time_ms.get(normalized_symbol),
        )

    def reset(self, symbol: str) -> None:
        normalized_symbol = symbol.upper()
        self._trades.pop(normalized_symbol, None)
        self._seen_ids.pop(normalized_symbol, None)
        self._buyer_quote_volume.pop(normalized_symbol, None)
        self._seller_quote_volume.pop(normalized_symbol, None)
        self._latest_trade_time_ms.pop(normalized_symbol, None)

    def _prune(self, symbol: str, now: float) -> None:
        queue = self._trades.setdefault(symbol, deque())
        cutoff = now - self.window_seconds
        removed_latest = False
        while queue and (queue[0][0] < cutoff or len(queue) > self.maximum_events):
            _received_at, trade = queue.popleft()
            self._seen_ids.setdefault(symbol, set()).discard(trade.trade_id)
            if trade.aggressor == "buyer":
                self._buyer_quote_volume[symbol] -= trade.quote_quantity
            else:
                self._seller_quote_volume[symbol] -= trade.quote_quantity
            removed_latest = removed_latest or (
                trade.trade_time_ms == self._latest_trade_time_ms.get(symbol)
            )
        if removed_latest:
            self._latest_trade_time_ms[symbol] = max(
                (trade.trade_time_ms for _, trade in queue),
                default=None,
            )
