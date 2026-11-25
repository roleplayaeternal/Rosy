from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time
from zoneinfo import ZoneInfo

from amity_engagement.services.publisher import Publisher


log = logging.getLogger(__name__)


class Scheduler:
    def __init__(
        self,
        *,
        publisher: Publisher,
        timezone: ZoneInfo,
        qotd_time: time,
        art_time: time,
        art_enabled: bool = True,
        interval_seconds: int = 60,
    ) -> None:
        self.publisher = publisher
        self.timezone = timezone
        self.qotd_time = qotd_time
        self.art_time = art_time
        self.art_enabled = art_enabled
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(self._run(), name="community-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task

    async def tick(self, now: datetime | None = None) -> None:
        now = now or datetime.now(self.timezone)
        today = now.date()

        if _is_due(now, self.qotd_time):
            try:
                await self.publisher.publish_qotd(today)
            except Exception:
                log.exception("Scheduled QOTD publish failed")

        if self.art_enabled and today.day == 1 and _is_due(now, self.art_time):
            try:
                await self.publisher.publish_art(today)
            except Exception:
                log.exception("Scheduled art publish failed")

    async def _run(self) -> None:
        while not self._stop.is_set():
            await self.tick()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
            except asyncio.TimeoutError:
                pass


def _is_due(now: datetime, scheduled: time) -> bool:
    return (now.hour, now.minute) >= (scheduled.hour, scheduled.minute)
