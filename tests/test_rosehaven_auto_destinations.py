"""Offline tests for automatic text/forum/thread destinations in the Rosehaven publisher."""
from __future__ import annotations

import importlib
import json
import sys
import types
from pathlib import Path

import pytest

from rosehaven_core import Step, compile_plan, selected_destinations


@pytest.fixture
def extension(monkeypatch):
    discord = types.ModuleType("discord")
    app_commands = types.ModuleType("discord.app_commands")
    discord.app_commands = app_commands

    class Permissions:
        view_channel = True
        send_messages = True
        send_messages_in_threads = True
        create_public_threads = True

    class TextChannel:
        def __init__(self, channel_id=101, name="text"):
            self.id, self.name = channel_id, name
        def permissions_for(self, user):
            return Permissions()

    class Thread:
        def __init__(self, channel_id=202, parent=None, name="rules"):
            self.id, self.parent = channel_id, parent
            self.parent_id = parent.id if parent else None
            self.name = name
            self.pinned = False
        async def edit(self, pinned=False, reason=None):
            self.pinned = pinned

    class ForumChannel:
        def __init__(self, channel_id=303, name="forum"):
            self.id, self.name = channel_id, name
            self.available_tags = []
            self.create_calls = []
        def permissions_for(self, user):
            return Permissions()
        async def create_thread(self, **kwargs):
            self.create_calls.append(kwargs)
            thread = Thread(400 + len(self.create_calls), self, kwargs["name"])
            msg = types.SimpleNamespace(id=500 + len(self.create_calls), channel=thread,
                                        content=kwargs["content"], jump_url="https://discord.com/test")
            self.register_created(thread)
            return types.SimpleNamespace(thread=thread, message=msg)
        def register_created(self, thread):
            pass

    class HTTPException(Exception):
        pass

    discord.TextChannel = TextChannel
    discord.Thread = Thread
    discord.ForumChannel = ForumChannel
    discord.HTTPException = HTTPException
    discord.AllowedMentions = types.SimpleNamespace(none=lambda: object())
    class Embed:
        def __init__(self): self.image_url = None
        def set_image(self, *, url): self.image_url = url
    discord.Embed = Embed
    monkeypatch.setitem(sys.modules, "discord", discord)
    monkeypatch.setitem(sys.modules, "discord.app_commands", app_commands)
    sys.modules.pop("rosehaven_extension", None)
    loaded = importlib.import_module("rosehaven_extension")
    yield loaded, discord
    sys.modules.pop("rosehaven_extension", None)


def _service(extension, mapping):
    service = extension.PublicationService.__new__(extension.PublicationService)
    service.guild_id = 77
    service.registry = {"messages": {}, "anchors": {}, "destinations": {}, "manual_links": {}}
    guild = types.SimpleNamespace(id=77, default_role=object(), me=object())
    service.client = types.SimpleNamespace(get_guild=lambda gid: guild)

    async def fetch(cid):
        return mapping[cid]
    service.fetch_channel = fetch
    service.save_job = lambda job: None
    service.persist_registry = lambda: None
    recorded = []
    service._record_message = lambda step, message, text: recorded.append((step.key, message.id))
    return service, recorded


def test_complete_manifest_compiles_with_auto_destinations():
    path = Path(__file__).resolve().parents[1] / "publication" / "rosehaven_publication_full_from_live_policies.json"
    if not path.exists():
        pytest.skip("Production publication manifest is intentionally excluded from public repository")
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["destinations"]["policies_moderation_tiers"]["type"] == "auto"
    assert doc["destinations"]["staff_guide"]["forum_per_resource"] is True
    assert selected_destinations(doc, "policies_moderation_tiers") == {"policies_moderation_tiers"}
    assert len(selected_destinations(doc, "1394748425358278846")) == 6
    plan = compile_plan(doc, verify_links=False)
    assert plan.message_count == 745  # Staff Overview has its own horizontal banner
    assert not plan.issues


@pytest.mark.asyncio
async def test_forum_document_created_once_and_reused(extension):
    ext, discord = extension
    forum = discord.ForumChannel()
    mapping = {forum.id: forum}
    forum.register_created = lambda thread: mapping.__setitem__(thread.id, thread)
    service, recorded = _service(ext, mapping)
    doc = {"destinations": {"policies_moderation_tiers": {
        "type": "auto", "channel_id": str(forum.id),
        "create_thread": {"name": "Moderation Tiers and Forgiveness", "pin": True, "tag_ids": []}}},
        "resources": [{"id": "moderation-tiers", "title": "Moderation Tiers and Forgiveness"}]}
    step = Step(kind="send", key="moderation-tiers.title.0", stage="substantive",
                resource="moderation-tiers", destination="policies_moderation_tiers", content="# Rules",
                embed_url="https://cdn.discordapp.com/tiers.png")
    job = {"pending": None}
    channel, created = await service.resolve_destination(doc, step, "# Rules", job)
    assert channel.id != forum.id
    assert created is not None
    assert not channel.pinned
    assert len(forum.create_calls) == 1
    assert forum.create_calls[0]["embed"].image_url == step.embed_url
    assert job["pending"] is None
    assert "policies_moderation_tiers" in service.registry["destinations"]
    assert recorded == [(step.key, created.id)]
    second = Step(kind="send", key="moderation-tiers.body.0", stage="substantive",
                  resource="moderation-tiers", destination="policies_moderation_tiers", content="More")
    reused, message = await service.resolve_destination(doc, second, "More", job)
    assert reused.id == channel.id and message is None
    assert len(forum.create_calls) == 1


@pytest.mark.asyncio
async def test_staff_forum_keeps_resources_in_separate_threads(extension):
    ext, discord = extension
    forum = discord.ForumChannel()
    mapping = {forum.id: forum}
    forum.register_created = lambda thread: mapping.__setitem__(thread.id, thread)
    service, recorded = _service(ext, mapping)
    doc = {"destinations": {"staff_guide": {"type": "auto", "channel_id": str(forum.id),
                    "forum_per_resource": True, "create_thread": {"pin": True}}},
           "resources": [{"id": "mod", "title": "Moderation Manual"},
                         {"id": "amb", "title": "Ambassador Manual"}]}
    s1 = Step(kind="send", key="mod.title.0", stage="substantive",
              resource="mod", destination="staff_guide", content="# Mod")
    s2 = Step(kind="send", key="amb.title.0", stage="substantive",
              resource="amb", destination="staff_guide", content="# Amb")
    j = {"pending": None}
    a, _ = await service.resolve_destination(doc, s1, s1.content, j)
    b, _ = await service.resolve_destination(doc, s2, s2.content, j)
    assert a.id != b.id
    assert a.name == "Moderation Manual" and b.name == "Ambassador Manual"
    assert len(forum.create_calls) == 2
    assert set(service.registry["destinations"]) == {"staff_guide::mod", "staff_guide::amb"}


@pytest.mark.asyncio
async def test_auto_text_channel_posts_directly(extension):
    ext, discord = extension
    channel = discord.TextChannel()
    service, _ = _service(ext, {channel.id: channel})
    doc = {"destinations": {"policies_moderation_tiers": {"type": "auto", "channel_id": str(channel.id)}}}
    step = Step(kind="send", key="mod.title.0", stage="substantive",
                resource="mod", destination="policies_moderation_tiers", content="Title")
    got, created = await service.resolve_destination(doc, step, step.content, {"pending": None})
    assert got is channel and created is None
    assert not service.registry["destinations"]


@pytest.mark.asyncio
async def test_auto_destination_preflight_handles_forum_without_false_send_message_error(extension):
    ext, discord = extension
    forum = discord.ForumChannel()
    service, _ = _service(ext, {forum.id: forum})
    doc = {"destinations": {"policies_moderation_tiers": {"type": "auto", "channel_id": str(forum.id)}}}
    step = Step(kind="send", key="mod.title.0", stage="substantive",
                resource="mod", destination="policies_moderation_tiers", content="Title")
    plan = types.SimpleNamespace(steps=[step])
    assert await service.assess_destinations(doc, plan) == []
    description = await service.describe_destinations(doc, plan)
    assert "ForumChannel" in description[0]

@pytest.mark.asyncio
async def test_forum_creation_requires_send_messages_not_create_public_threads(extension):
    """Discord forum creation ignores CREATE_PUBLIC_THREADS, per the API."""
    ext, discord = extension
    forum = discord.ForumChannel()
    perms = types.SimpleNamespace(view_channel=True, send_messages=True,
                                  send_messages_in_threads=True,
                                  create_public_threads=False)
    forum.permissions_for = lambda user: perms
    service, _ = _service(ext, {forum.id: forum})
    doc = {"destinations": {"policy": {"type": "auto", "channel_id": str(forum.id)}}}
    step = Step(kind="send", key="policy.title.0", stage="substantive",
                resource="policy", destination="policy", content="Title")
    plan = types.SimpleNamespace(steps=[step])
    assert await service.assess_destinations(doc, plan) == []


@pytest.mark.asyncio
async def test_forum_missing_send_messages_is_blocked(extension):
    ext, discord = extension
    forum = discord.ForumChannel()
    perms = types.SimpleNamespace(view_channel=True, send_messages=False,
                                  send_messages_in_threads=True,
                                  create_public_threads=True)
    forum.permissions_for = lambda user: perms
    service, _ = _service(ext, {forum.id: forum})
    doc = {"destinations": {"policy": {"type": "auto", "channel_id": str(forum.id)}}}
    step = Step(kind="send", key="policy.title.0", stage="substantive",
                resource="policy", destination="policy", content="Title")
    issues = await service.assess_destinations(doc, types.SimpleNamespace(steps=[step]))
    assert len(issues) == 1 and "Send Messages (required to create forum posts)" in issues[0]


@pytest.mark.asyncio
async def test_forum_missing_send_messages_in_threads_is_blocked(extension):
    ext, discord = extension
    forum = discord.ForumChannel()
    perms = types.SimpleNamespace(view_channel=True, send_messages=True,
                                  send_messages_in_threads=False,
                                  create_public_threads=True)
    forum.permissions_for = lambda user: perms
    service, _ = _service(ext, {forum.id: forum})
    doc = {"destinations": {"policy": {"type": "auto", "channel_id": str(forum.id)}}}
    step = Step(kind="send", key="policy.title.0", stage="substantive",
                resource="policy", destination="policy", content="Title")
    issues = await service.assess_destinations(doc, types.SimpleNamespace(steps=[step]))
    assert len(issues) == 1 and "Send Messages in Threads" in issues[0]


def test_publishing_sequence_has_no_unpublished_cross_document_dependencies():
    """Simulate the documented content -> navigation -> master process."""
    from rosehaven_core import select_plan
    root = Path(__file__).resolve().parents[1]
    manifest = root / 'publication/rosehaven_publication_full_from_live_policies.json'
    if not manifest.exists():
        pytest.skip('Production publication manifest is intentionally excluded from public repository')
    document = json.loads(manifest.read_text(encoding='utf-8'))
    lines = (root / 'publication/rosehaven_publication_publish_order.txt').read_text(encoding='utf-8')
    # The dependency-critical source order in the checked-in publication instructions.
    order = [
        'policies_moderation_tiers', 'policies_partnerships_advertising', 'all_ages_servers',
        'mature_rp_servers', 'adult_personal_rp_ads', 'all_ages_personal_rp_ads',
        'non_english_servers', 'iso_offering', 'policies_community_policies',
        'non_rp_advertising', 'policies_terms_privacy_data_use',
        'policies_union_member_rights', 'staff_guide', 'server_info',
        'policies_getting_most_rosehaven',
    ]
    assert all(key in lines for key in order)
    anchors, manual = set(), set()
    for phase, keys in [('content', order), ('navigation', order), ('master', ['server_info'])]:
        for key in keys:
            source = dict(document)
            if phase != 'master':
                source['resources'] = [r for r in document['resources'] if r['destination'] == key]
                source['destinations'] = {key: document['destinations'][key]}
                source.pop('master_index', None)
            full = compile_plan(source, known_anchors=anchors, known_manual=manual, verify_links=False)
            plan = select_plan(document, full, channel=key, phase=phase,
                               known_anchors=anchors, known_manual=manual)
            assert not plan.issues, (phase, key, plan.issues)
            for step in plan.steps:
                if step.kind == 'pause':
                    manual.update(step.bindings)  # Assumes operator completed manual checkpoint.
                elif step.kind == 'send':
                    if step.anchor:
                        anchors.add(step.anchor)
                    if step.resource and step.stage == 'substantive':
                        anchors.add(step.resource)
    assert len(manual) == 8


@pytest.mark.asyncio
async def test_required_forum_tag_blocks_when_not_configured(extension):
    ext, discord = extension
    forum = discord.ForumChannel()
    forum.flags = types.SimpleNamespace(require_tag=True)
    service, _ = _service(ext, {forum.id: forum})
    doc = {'destinations': {'policy': {'type': 'auto', 'channel_id': str(forum.id),
                                      'create_thread': {'tag_ids': []}}}}
    step = Step(kind='send', key='policy.title.0', stage='substantive',
                resource='policy', destination='policy', content='Title')
    issues = await service.assess_destinations(doc, types.SimpleNamespace(steps=[step]))
    assert any('requires at least one forum tag' in issue for issue in issues)
