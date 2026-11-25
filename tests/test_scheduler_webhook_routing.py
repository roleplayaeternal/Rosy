from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from amity_engagement.scheduler import Scheduler


class FakePublisher:
    def __init__(self):
        self.qotd_calls = 0
        self.art_calls = 0

    async def publish_qotd(self, target):
        self.qotd_calls += 1

    async def publish_art(self, target):
        self.art_calls += 1


@pytest.mark.asyncio
async def test_art_scheduler_is_disabled_without_art_webhook():
    publisher = FakePublisher()
    scheduler = Scheduler(
        publisher=publisher,
        timezone=ZoneInfo("America/Chicago"),
        qotd_time=datetime.strptime("12:00", "%H:%M").time(),
        art_time=datetime.strptime("10:00", "%H:%M").time(),
        art_enabled=False,
    )
    await scheduler.tick(datetime(2026, 8, 1, 12, 30, tzinfo=ZoneInfo("America/Chicago")))
    assert publisher.qotd_calls == 1
    assert publisher.art_calls == 0
