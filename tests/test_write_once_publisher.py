"""Write-once safeguard for Rosehaven posts, using a fake Discord transport."""
from __future__ import annotations

import hashlib
import importlib
import sys
import types

import pytest

from rosehaven_core import PublicationError, Step


@pytest.fixture
def extension(monkeypatch):
    discord = types.ModuleType("discord")
    app_commands = types.ModuleType("discord.app_commands")
    discord.app_commands = app_commands
    monkeypatch.setitem(sys.modules, "discord", discord)
    monkeypatch.setitem(sys.modules, "discord.app_commands", app_commands)
    sys.modules.pop("rosehaven_extension", None)
    loaded = importlib.import_module("rosehaven_extension")
    yield loaded
    sys.modules.pop("rosehaven_extension", None)


def _make_service(extension, live_text: str):
    edited = []
    recorded = []

    class Message:
        content = live_text
        id = 99
        author = types.SimpleNamespace(id=7)

        async def edit(self, **kwargs):
            edited.append(kwargs)

    class Channel:
        async def fetch_message(self, message_id):
            assert message_id == 99
            return Message()

    service = extension.PublicationService.__new__(extension.PublicationService)
    service.client = types.SimpleNamespace(user=types.SimpleNamespace(id=7))
    service.registry = {"messages": {"r.title.0": {
        "channel_id": "88",
        "message_id": "99",
        "hash": hashlib.sha256(live_text.encode("utf-8")).hexdigest(),
    }}, "anchors": {}, "manual_links": {}, "destinations": {}}

    async def channel(channel_id):
        assert channel_id == 88
        return Channel()

    service.fetch_channel = channel
    service._record_message = lambda step, message, text: recorded.append((step.key, text))
    return service, edited, recorded


@pytest.mark.asyncio
async def test_rerun_skips_identical_message_without_edit(extension):
    service, edited, recorded = _make_service(extension, "# Published")
    step = Step(kind="send", key="r.title.0", stage="substantive",
                resource="r", destination="rules", content="# Published")
    job = {"unchanged_count": 0, "edit_count": 0}
    await service.perform_step({}, step, job)
    assert job["unchanged_count"] == 1
    assert job["edit_count"] == 0
    assert not edited
    assert recorded == [("r.title.0", "# Published")]


@pytest.mark.asyncio
async def test_changed_json_refuses_to_edit_existing_post(extension):
    service, edited, recorded = _make_service(extension, "# Published")
    step = Step(kind="send", key="r.title.0", stage="substantive",
                resource="r", destination="rules", content="# Different")
    job = {"unchanged_count": 0, "edit_count": 0}
    with pytest.raises(PublicationError, match="Refusing to edit or duplicate"):
        await service.perform_step({}, step, job)
    assert not edited and not recorded
    assert job["edit_count"] == 0
