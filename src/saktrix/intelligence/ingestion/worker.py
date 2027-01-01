from __future__ import annotations

import asyncio
import math
import os
import random
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol, TypeVar

from ..evidence import EvidenceItem, EvidenceSourceType
from ..persistence import IntelligenceStoreWriter
from .config import (
    ProviderAvailabilityStatus,
    ProviderRequirement,
)

T = TypeVar("T")


class EvidenceAdapter(Protocol):
    provider_id: str
    source_type: EvidenceSourceType

    async def fetch(self) -> Sequence[object]: ...

    def normalize(self, payload: object, ingested_at: datetime) -> EvidenceItem: ...


class IngestionStatus(StrEnum):
    DISABLED = "disabled"
    UNCONFIGURED = "unconfigured"
    RATE_LIMITED = "rate_limited"
    BACKING_OFF = "backing_off"
    CIRCUIT_OPEN = "circuit_open"
    INGESTED = "ingested"
    FAILED = "failed"


class ProviderNotConfiguredError(RuntimeError):
    def __init__(self, missing_settings: tuple[str, ...]) -> None:
        self.missing_settings = missing_settings
        super().__init__("Provider adapter is not configured")


@dataclass(frozen=True)
class IngestionResult:
    provider_id: str
    status: IngestionStatus
    stored: int = 0
    duplicates: int = 0
    dead_lettered: int = 0
    retry_after_seconds: float | None = None
    error_type: str | None = None
    missing_settings: tuple[str, ...] = ()


class ProviderIngestionWorker:
    def __init__(
        self,
        requirement: ProviderRequirement,
        adapter: EvidenceAdapter | None,
        store: IntelligenceStoreWriter,
        *,
        environment: Mapping[str, str] | None = None,
        credential_presence: Mapping[str, bool] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.availability = requirement.resolve(
            os.environ if environment is None else environment,
            adapter_registered=adapter is not None,
            credential_presence=credential_presence,
        )
        if adapter is not None and (
            adapter.provider_id != requirement.provider_id
            or adapter.source_type != requirement.source_type
        ):
            raise ValueError("Provider adapter identity does not match its requirement")
        initial_time = monotonic()
        if not math.isfinite(initial_time) or initial_time < 0:
            raise ValueError("Provider monotonic clock must return a finite non-negative value")
        self.requirement = requirement
        self.adapter = adapter
        self.store = store
        self._monotonic = monotonic
        self._jitter = jitter
        self._failure_count = 0
        self._next_allowed_at = 0.0
        self._circuit_open_until: float | None = None

    async def ingest_once(self) -> IngestionResult:
        if self.availability.status == ProviderAvailabilityStatus.DISABLED:
            return IngestionResult(self.requirement.provider_id, IngestionStatus.DISABLED)
        if self.availability.status == ProviderAvailabilityStatus.UNCONFIGURED:
            return IngestionResult(
                self.requirement.provider_id,
                IngestionStatus.UNCONFIGURED,
                missing_settings=self.availability.missing_settings,
            )

        now = self._monotonic()
        if self._circuit_open_until is not None:
            if now < self._circuit_open_until:
                return IngestionResult(
                    self.requirement.provider_id,
                    IngestionStatus.CIRCUIT_OPEN,
                    retry_after_seconds=self._circuit_open_until - now,
                )
            self._circuit_open_until = None
        if now < self._next_allowed_at:
            status = (
                IngestionStatus.BACKING_OFF
                if self._failure_count
                else IngestionStatus.RATE_LIMITED
            )
            return IngestionResult(
                self.requirement.provider_id,
                status,
                retry_after_seconds=self._next_allowed_at - now,
            )

        adapter = self.adapter
        if adapter is None:
            raise RuntimeError("Ready provider worker lost its adapter")

        try:
            payloads = await adapter.fetch()
            if not isinstance(payloads, Sequence) or isinstance(payloads, (str, bytes)):
                raise TypeError("Provider fetch must return a sequence of payloads")
            stored = 0
            duplicates = 0
            dead_lettered = 0
            for payload in payloads:
                try:
                    item = adapter.normalize(payload, datetime.now(UTC))
                    if (
                        item.source_type != self.requirement.source_type
                        or item.auth_mode != self.requirement.auth_mode
                    ):
                        raise ValueError("Normalized evidence does not match provider contract")
                except Exception as exc:  # noqa: BLE001 - isolate malformed provider records
                    await self._await_future(
                        self.store.append_dead_letter(
                            self.requirement.provider_id,
                            payload,
                            type(exc).__name__,
                        )
                    )
                    dead_lettered += 1
                    continue
                inserted = await self._await_future(self.store.append_evidence(item))
                if inserted:
                    stored += 1
                else:
                    duplicates += 1
            self._failure_count = 0
            self._circuit_open_until = None
            self._next_allowed_at = (
                self._monotonic() + self.requirement.minimum_interval_seconds
            )
            return IngestionResult(
                self.requirement.provider_id,
                IngestionStatus.INGESTED,
                stored=stored,
                duplicates=duplicates,
                dead_lettered=dead_lettered,
            )
        except ProviderNotConfiguredError as exc:
            return IngestionResult(
                self.requirement.provider_id,
                IngestionStatus.UNCONFIGURED,
                missing_settings=exc.missing_settings,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - normalize arbitrary adapter failures
            return self._record_failure(type(exc).__name__)

    async def run(
        self,
        stop: asyncio.Event,
        on_result: Callable[[IngestionResult], None] | None = None,
    ) -> None:
        while not stop.is_set():
            result = await self.ingest_once()
            if on_result is not None:
                on_result(result)
            delay = max(
                self.requirement.poll_interval_seconds,
                result.retry_after_seconds or 0,
            )
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                continue

    def _record_failure(self, error_type: str) -> IngestionResult:
        self._failure_count += 1
        exponential = min(
            self.requirement.backoff_base_seconds
            * (2 ** min(self._failure_count - 1, 60)),
            self.requirement.backoff_max_seconds,
        )
        jitter = self._jitter(0, exponential * 0.25)
        if not math.isfinite(jitter) or jitter < 0:
            raise ValueError("Provider retry jitter must be finite and non-negative")
        delay = min(exponential + jitter, self.requirement.backoff_max_seconds)
        self._next_allowed_at = self._monotonic() + delay
        if self._failure_count >= self.requirement.failure_threshold:
            circuit_delay = max(delay, self.requirement.circuit_reset_seconds)
            self._circuit_open_until = self._monotonic() + circuit_delay
            self._next_allowed_at = self._circuit_open_until
            return IngestionResult(
                self.requirement.provider_id,
                IngestionStatus.CIRCUIT_OPEN,
                retry_after_seconds=circuit_delay,
                error_type=error_type,
            )
        return IngestionResult(
            self.requirement.provider_id,
            IngestionStatus.FAILED,
            retry_after_seconds=delay,
            error_type=error_type,
        )

    @staticmethod
    async def _await_future(future: Future[T]) -> T:
        return await asyncio.wrap_future(future)
