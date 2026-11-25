import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from amity_engagement.content_store import ContentStore
from amity_engagement.services.publisher import Publisher
from amity_engagement.services.x_client import XPostResult
from amity_engagement.utils.state_manager import StateManager


class FakeX:
    username = "example"

    def __init__(self):
        self.create_calls = 0
        self.recovery_calls = 0
        self.recovery_result = None
        self.create_args = []

    async def create_post(self, text, *, reply_to=None, community_id=None):
        self.create_calls += 1
        self.create_args.append(
            {"text": text, "reply_to": reply_to, "community_id": community_id}
        )
        return XPostResult(post_id=str(100 + self.create_calls), text=text)

    async def find_recent_exact_post(self, text, *, start_time=None, max_results=10):
        self.recovery_calls += 1
        return self.recovery_result

    def post_url(self, post_id):
        return f"https://x.com/example/status/{post_id}"


class FlakyDiscord:
    def __init__(self):
        self.calls = 0
        self.fail_first = True

    async def send(self, text, *, allowed_role_id=None):
        self.calls += 1
        if self.fail_first:
            self.fail_first = False
            raise RuntimeError("temporary discord failure")
        return ["999"]


class GoodDiscord:
    def __init__(self):
        self.calls = 0

    async def send(self, text, *, allowed_role_id=None):
        self.calls += 1
        return ["999"]


def _content(tmp_path: Path) -> ContentStore:
    q = tmp_path / "q.json"
    a = tmp_path / "a.json"
    q.write_text(
        json.dumps({"prompts": {"08-07": {"id": "q-08-07", "text": "Question"}}}),
        encoding="utf-8",
    )
    a.write_text(
        json.dumps(
            {
                "months": {
                    "august": {
                        "id": "art-august",
                        "trends": [],
                        "monthly_prompt_title": "Summer Night",
                        "monthly_prompt": "Prompt",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return ContentStore(q, a, strict=False)


@pytest.mark.asyncio
async def test_discord_retry_does_not_repost_to_x(tmp_path: Path):
    x = FakeX()
    discord = FlakyDiscord()
    publisher = Publisher(
        content=_content(tmp_path),
        state=StateManager(tmp_path / "state.json"),
        x_service=x,
        qotd_discord_service=discord,
        art_discord_service=discord,
        dry_run=False,
    )

    with pytest.raises(RuntimeError):
        await publisher.publish_qotd(date(2026, 8, 7))

    result = await publisher.publish_qotd(date(2026, 8, 7))
    assert result["status"] == "complete"
    assert x.create_calls == 1
    assert discord.calls == 2


@pytest.mark.asyncio
async def test_ambiguous_crash_recovers_x_post_instead_of_duplicate(tmp_path: Path):
    x = FakeX()
    x.recovery_result = XPostResult(post_id="777", text="Question of the Day - Worldbuilding\n\nQuestion")
    discord = GoodDiscord()
    state = StateManager(tmp_path / "state.json")
    publisher = Publisher(
        content=_content(tmp_path),
        state=state,
        x_service=x,
        qotd_discord_service=discord,
        art_discord_service=discord,
        dry_run=False,
    )

    job_id = "qotd:2026-08-07"
    content_hash = hashlib.sha256("Question".encode("utf-8")).hexdigest()
    state.ensure_job(job_id, prompt_id="q-08-07", content_hash=content_hash)
    state.update(
        job_id,
        x_pending_index=0,
        x_pending_text_hash="ambiguous",
        x_attempted_at=datetime.now(timezone.utc).isoformat(),
    )

    result = await publisher.publish_qotd(date(2026, 8, 7))
    assert result["status"] == "complete"
    assert result["x_post_ids"] == ["777"]
    assert x.recovery_calls == 1
    assert x.create_calls == 0
    assert discord.calls == 1


@pytest.mark.asyncio
async def test_recovery_lookup_miss_posts_once_and_continues(tmp_path: Path):
    x = FakeX()
    discord = GoodDiscord()
    state = StateManager(tmp_path / "state.json")
    publisher = Publisher(
        content=_content(tmp_path),
        state=state,
        x_service=x,
        qotd_discord_service=discord,
        art_discord_service=discord,
        dry_run=False,
    )

    job_id = "qotd:2026-08-07"
    content_hash = hashlib.sha256("Question".encode("utf-8")).hexdigest()
    state.ensure_job(job_id, prompt_id="q-08-07", content_hash=content_hash)
    state.update(
        job_id,
        x_pending_index=0,
        x_pending_text_hash="ambiguous",
        x_attempted_at=datetime.now(timezone.utc).isoformat(),
    )

    result = await publisher.publish_qotd(date(2026, 8, 7))
    assert result["status"] == "complete"
    assert x.recovery_calls == 1
    assert x.create_calls == 1

@pytest.mark.asyncio
async def test_qotd_and_art_use_separate_discord_webhooks(tmp_path: Path):
    x = FakeX()
    qotd_discord = GoodDiscord()
    art_discord = GoodDiscord()
    publisher = Publisher(
        content=_content(tmp_path),
        state=StateManager(tmp_path / "state.json"),
        x_service=x,
        qotd_discord_service=qotd_discord,
        art_discord_service=art_discord,
        dry_run=False,
    )

    await publisher.publish_qotd(date(2026, 8, 7))
    assert qotd_discord.calls == 1
    assert art_discord.calls == 0

    await publisher.publish_art(date(2026, 8, 1))
    assert qotd_discord.calls == 1
    assert art_discord.calls == 1


@pytest.mark.asyncio
async def test_missing_art_webhook_blocks_x_before_art_publish(tmp_path: Path):
    x = FakeX()
    publisher = Publisher(
        content=_content(tmp_path),
        state=StateManager(tmp_path / "state.json"),
        x_service=x,
        qotd_discord_service=GoodDiscord(),
        art_discord_service=None,
        dry_run=False,
    )

    with pytest.raises(RuntimeError, match="Art Discord webhook is not configured"):
        await publisher.publish_art(date(2026, 8, 1))
    assert x.create_calls == 0


@pytest.mark.asyncio
async def test_qotd_root_posts_to_configured_x_community(tmp_path: Path):
    x = FakeX()
    publisher = Publisher(
        content=_content(tmp_path),
        state=StateManager(tmp_path / "state.json"),
        x_service=x,
        qotd_discord_service=GoodDiscord(),
        art_discord_service=GoodDiscord(),
        dry_run=False,
        qotd_community_id="1895324792867479797",
    )

    await publisher.publish_qotd(date(2026, 8, 7))
    assert x.create_args[0]["community_id"] == "1895324792867479797"


@pytest.mark.asyncio
async def test_art_does_not_post_to_qotd_x_community(tmp_path: Path):
    x = FakeX()
    publisher = Publisher(
        content=_content(tmp_path),
        state=StateManager(tmp_path / "state.json"),
        x_service=x,
        qotd_discord_service=GoodDiscord(),
        art_discord_service=GoodDiscord(),
        dry_run=False,
        qotd_community_id="1895324792867479797",
    )

    await publisher.publish_art(date(2026, 8, 1))
    assert x.create_args[0]["community_id"] is None
