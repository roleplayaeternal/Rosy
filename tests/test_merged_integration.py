"""Offline integration regression tests; no Discord login, X calls, or webhook calls."""
from __future__ import annotations

import ast
import asyncio
import importlib
import sys
import types
from datetime import date
from pathlib import Path

import pytest


class FakeTree:
    def __init__(self):
        self.commands = {}

    def command(self, *, name, description, guild):
        def decorate(fn):
            if name in self.commands:
                raise RuntimeError(f"Command name collision: {name}")
            self.commands[name] = (fn, guild.id)
            return fn
        return decorate


class FakeClient:
    def __init__(self):
        self.tree = FakeTree()
        self.listeners = {}

    def add_listener(self, fn, *, name):
        self.listeners.setdefault(name, []).append(fn)


@pytest.fixture
def integration(monkeypatch):
    # The source is intentionally testable without discord.py being installed.
    # The real deployment uses discord.py 2.6+ from requirements.txt.
    discord = types.ModuleType("discord")
    discord.Object = lambda *, id: types.SimpleNamespace(id=id)
    monkeypatch.setitem(sys.modules, "discord", discord)
    sys.modules.pop("amity_engagement.integration", None)
    module = importlib.import_module("amity_engagement.integration")
    yield module
    sys.modules.pop("amity_engagement.integration", None)


def _config(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "test-token-not-used-for-network")
    monkeypatch.setenv("DISCORD_ALLOWED_USER_IDS", "12345")
    monkeypatch.setenv("DRY_RUN", "true")
    # Keep this isolated dry-run fixture independent of the private .env file.
    monkeypatch.setenv("DISCORD_QOTD_WEBHOOK_URL", "")
    monkeypatch.setenv("DISCORD_ART_WEBHOOK_URL", "")
    monkeypatch.setenv("DISCORD_QOTD_ROLE_ID", "725161552382001203")
    monkeypatch.setenv("X_QOTD_COMMUNITY_ID", "1895324792867479797")
    from amity_engagement.config import Settings, PACKAGE_DIR
    settings = Settings.from_env()
    assert settings.state_path == PACKAGE_DIR / "state/state.json"
    return settings


def test_register_is_disabled_by_default(integration, monkeypatch):
    monkeypatch.delenv("AMITY_ENABLED", raising=False)
    client = FakeClient()
    assert integration.register_amity(client, 716097476754407476) is None
    assert client.tree.commands == {}
    assert client.listeners == {}


def test_registration_is_single_client_and_scoped(integration, monkeypatch):
    monkeypatch.setenv("AMITY_ENABLED", "true")
    monkeypatch.setenv("AMITY_COMMAND_GUILD_ID", "22222")
    _config(monkeypatch)
    client = FakeClient()
    service = integration.register_amity(client, 716097476754407476)
    assert service is not None
    assert set(client.tree.commands) == {
        "status", "preview-qotd", "preview-art", "post-qotd", "force-qotd", "post-art"
    }
    assert set(guild for _, guild in client.tree.commands.values()) == {22222}
    assert client.listeners == {}
    assert client.tree.commands["force-qotd"][0].__name__ == "force_qotd"


@pytest.mark.asyncio
async def test_auth_guard_blocks_non_allowlisted_user(integration, monkeypatch):
    monkeypatch.setenv("AMITY_ENABLED", "true")
    monkeypatch.delenv("AMITY_COMMAND_GUILD_ID", raising=False)
    _config(monkeypatch)
    client = FakeClient()
    service = integration.register_amity(client, 11111)

    class FakeResponse:
        def __init__(self):
            self.messages = []

        def is_done(self):
            return False

        async def send_message(self, message, ephemeral=False):
            self.messages.append((message, ephemeral))

    interaction = types.SimpleNamespace(
        guild_id=11111, user=types.SimpleNamespace(id=99999),
        response=FakeResponse(), command=types.SimpleNamespace(qualified_name="post-qotd")
    )
    await client.tree.commands["post-qotd"][0](interaction)
    assert interaction.response.messages == [("Not authorized to use Amity commands.", True)]

    interaction.response = FakeResponse()
    interaction.user.id = 12345
    interaction.guild_id = 99999
    await client.tree.commands["post-qotd"][0](interaction)
    assert interaction.response.messages and interaction.response.messages[0][1] is True


@pytest.mark.asyncio
async def test_locked_publisher_prevents_concurrent_reposts(integration):
    class FakePoster:
        def __init__(self):
            self.calls = 0
            self.active = 0
            self.max_active = 0

        async def publish_qotd(self, target):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            await asyncio.sleep(0)
            self.active -= 1
            self.calls += 1
            return {"status": "complete" if self.calls == 1 else "already_complete"}

    p = FakePoster()
    locked = integration._LockedPublisher(p)
    values = await asyncio.gather(*[locked.publish_qotd(date(2026, 11, 21)) for _ in range(9)])
    assert p.max_active == 1
    assert [item["status"] for item in values].count("complete") == 1


def test_entrypoint_contains_one_login_and_both_registrations():
    main_source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(main_source)
    assert main_source.count("client.run(TOKEN") == 1
    assert "register_rosehaven(client, GUILD_ID)" in main_source
    assert "register_amity(client, GUILD_ID)" in main_source
    assert "await self.amity_service.setup()" in main_source
    assert "await self.amity_service.close()" in main_source
    assert "self.tree.sync(guild=other_guild)" in main_source
    assert "await client.amity_service.on_ready()" in main_source

@pytest.mark.asyncio
async def test_service_initializes_starts_once_and_closes_without_network(integration, monkeypatch, tmp_path):
    from dataclasses import replace
    monkeypatch.setenv("AMITY_ENABLED", "true")
    monkeypatch.delenv("AMITY_COMMAND_GUILD_ID", raising=False)
    settings = replace(_config(monkeypatch), state_path=tmp_path / "state.json")
    monkeypatch.setattr(integration.Settings, "from_env", classmethod(lambda cls: settings))
    client = FakeClient()
    service = integration.register_amity(client, 716097476754407476)
    await service.setup()
    assert service.initialized
    assert service.content is not None
    assert service.publisher is not None
    assert service.scheduler is not None
    assert service.state is not None
    assert service.state.path == tmp_path / "state.json"
    await service.on_ready()
    first = service.scheduler._task
    assert first is not None
    await service.on_ready()  # reconnect must not schedule a second worker
    assert service.scheduler._task is first
    await service.close()
    assert first.done()
    assert service.qotd_webhook is None  # optional in dry-run mode
    assert service.art_webhook is None
