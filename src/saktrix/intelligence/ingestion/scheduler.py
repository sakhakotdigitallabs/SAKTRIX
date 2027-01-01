from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Awaitable, Callable


class AsyncJobScheduler:
    def __init__(
        self,
        interval_seconds: float,
        job: Callable[[], Awaitable[None]],
        on_error: Callable[[Exception], None],
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("Scheduler interval must be positive")
        self.interval_seconds = interval_seconds
        self.job = job
        self.on_error = on_error

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.job()
            except asyncio.CancelledError:
                raise
            except (OSError, RuntimeError, ValueError, TypeError, sqlite3.Error) as exc:
                self.on_error(exc)
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.interval_seconds)
            except TimeoutError:
                continue
