"""Offline tests for the pre-publish overwrite prompt, ledger and patcher."""
import asyncio
import json
import subprocess
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))
sys.path.insert(0, str(ROOT_DIR / "scripts"))

discord = pytest.importorskip("discord")
if not hasattr(discord, "ui"):
    # Other test modules install a bare discord stub when collected first.
    pytest.skip("needs real discord.py; run this file on its own", allow_module_level=True)
import rosehaven_extension as rx  # noqa: E402
import rosy_publish_safety as safety  # noqa: E402
from rosehaven_core import Plan, Step  # noqa: E402

GUILD = 555
BOT = 42


def not_found():
    return discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")


def snowflake(n):
    # A recent snowflake so the bulk-delete path is used.
    ms = int(datetime.now(timezone.utc).timestamp() * 1000) - 1420070400000
    return (ms << 22) + n


class Author:
    def __init__(self, uid):
        self.id = uid


class Msg:
    def __init__(self, mid, channel, content, author=BOT):
        self.id, self.channel, self.content, self.author = mid, channel, content, Author(author)
        self.jump_url = f"https://discord.com/channels/{GUILD}/{channel.id}/{mid}"
        self.embeds = []


class Partial:
    def __init__(self, channel, mid):
        self.channel, self.id = channel, mid

    async def delete(self):
        self.channel.deleted.append(self.id)
        self.channel.messages = [m for m in self.channel.messages if m.id != self.id]


class Chan:
    def __init__(self, cid, guild=None, owner_id=None, name="", parent_id=None):
        self.id, self.owner_id, self.name, self.parent_id = cid, owner_id, name, parent_id
        self.guild = types.SimpleNamespace(id=GUILD)
        self.messages, self.deleted, self.thread_deleted = [], [], False

    def history(self, limit=None, after=None, before=None, oldest_first=False):
        items = sorted(self.messages, key=lambda m: m.id, reverse=not oldest_first)
        if after is not None:
            items = [m for m in items if m.id > after.id]
        if before is not None:
            items = [m for m in items if m.id < before.id]
        if limit:
            items = items[:limit]

        async def gen():
            for m in items:
                yield m
        return gen()

    async def fetch_message(self, mid):
        for m in self.messages:
            if m.id == mid:
                return m
        raise not_found()

    def get_partial_message(self, mid):
        return Partial(self, mid)

    async def delete_messages(self, objs, reason=None):
        for o in objs:
            await Partial(self, o.id).delete()

    async def delete(self, reason=None):
        self.thread_deleted = True


class Forum(Chan):
    def __init__(self, cid):
        super().__init__(cid)
        self.archived = []

    def archived_threads(self, limit=None):
        async def gen():
            for t in self.archived:
                yield t
        return gen()


class Guild:
    def __init__(self):
        self.active = []

    async def active_threads(self):
        return list(self.active)


class Client:
    def __init__(self):
        self.user = types.SimpleNamespace(id=BOT)
        self.channels = {}
        self.guild = Guild()

    def get_channel(self, cid):
        return self.channels.get(cid)

    async def fetch_channel(self, cid):
        if cid in self.channels:
            return self.channels[cid]
        raise not_found()

    def get_guild(self, gid):
        return self.guild


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "publication_state"
    jobs = root / "jobs"
    jobs.mkdir(parents=True)
    monkeypatch.setattr(rx, "ROOT", root)
    monkeypatch.setattr(rx, "JOBS", jobs)
    monkeypatch.setattr(rx, "REGISTRY_PATH", root / "published-links.json")
    monkeypatch.setattr(discord, "ForumChannel", Forum)
    safety._LEDGERS.clear()
    client = Client()
    srv = rx.PublicationService(client=client, guild_id=GUILD)
    return srv, client


def document():
    return {
        "guild_id": str(GUILD), "assets": {}, "external_links": {},
        "destinations": {
            "policies_quick_guide": {"type": "forum", "forum_id": "900"},
            "server_info": {"type": "channel", "channel_id": "800"},
        },
        "resources": [{"id": "quick-guide", "title": "Quick Guide", "destination": "policies_quick_guide"},
                      {"id": "server-info", "title": "Server Info", "destination": "server_info"}],
    }


def plan():
    return Plan(steps=[
        Step(kind="send", key="quick-guide.title.0", stage="substantive", resource="quick-guide",
             destination="policies_quick_guide", content="Quick guide", reservation=True),
        Step(kind="send", key="quick-guide.body.1", stage="substantive", resource="quick-guide",
             destination="policies_quick_guide", content="Body"),
        Step(kind="send", key="server-info.body.0", stage="substantive", resource="server-info",
             destination="server_info", content="Info A"),
        Step(kind="send", key="server-info.body.1", stage="substantive", resource="server-info",
             destination="server_info", content="Info B"),
    ])


def rec(key, channel, mid, resource, dest, refs=()):
    return {"message_id": str(mid), "channel_id": str(channel), "url": f"https://discord.com/channels/{GUILD}/{channel}/{mid}",
            "resource": resource, "destination": dest, "stage": "substantive", "references": list(refs)}


def test_pass_label_uses_file_name():
    assert safety.pass_label({}, "Rosehaven-Pass-04-Server-Info-Reviewed (1).json") == "rosehaven-pass-04-server-info-reviewed"
    assert safety.pass_label({"source": {"pass_id": "Pass 05"}}, "x.json") == "pass-05"


def test_compute_and_apply_removal_scopes_to_the_pass():
    registry = {"messages": {
        "server-info.body.0": rec("server-info.body.0", 800, 1, "server-info", "server_info"),
        "other.body.0": rec("other.body.0", 700, 2, "other", "other_dest", refs=["server-info"]),
    }, "anchors": {"server-info": {"message_key": "server-info.body.0", "url": "u"},
                   "other": {"message_key": "other.body.0", "url": "v"}},
        "destinations": {"policies_quick_guide": {"thread_id": "901"}, "other_dest": {"thread_id": "1"},
                         "staff_guide::quick-guide": {"thread_id": "2"}},
        "manual_links": {}}
    removal = safety.compute_removal(registry, plan())
    assert removal.keys == {"server-info.body.0"}
    assert removal.anchors == {"server-info"}
    assert removal.destinations == {"policies_quick_guide"}
    assert removal.dependents == {"other.body.0": ["server-info"]}
    removed = safety.apply_removal(registry, removal)
    assert set(registry["messages"]) == {"other.body.0"}
    assert set(registry["destinations"]) == {"other_dest", "staff_guide::quick-guide"}
    assert set(removed["messages"]) == {"server-info.body.0"}


def test_scan_flags_thread_mapping_without_starter_like_the_screenshot(env):
    srv, client = env
    forum = Forum(900)
    thread = Chan(901, owner_id=BOT, name="Quick Guide", parent_id=900)
    client.channels.update({900: forum, 901: thread, 800: Chan(800)})
    srv.registry["destinations"]["policies_quick_guide"] = {"thread_id": "901", "forum_id": "900", "name": "Quick Guide"}
    report = asyncio.run(safety.scan(srv, document(), plan(), "pass-01"))
    assert report.needs_prompt
    assert [i.key for i in report.orphan_mappings] == ["policies_quick_guide"]
    assert [i.thread_id for i in report.delete_threads()] == ["901"]
    assert "reconcile before resuming" in report.summary()


def test_scan_classifies_saved_posts_and_untracked_old_posts(env):
    srv, client = env
    info = Chan(800)
    client.channels.update({800: info, 900: Forum(900)})
    a, b, old = snowflake(1), snowflake(2), snowflake(0)
    info.messages = [Msg(a, info, "Info A"), Msg(old, info, "old copy from before a reset")]
    srv.registry["messages"]["server-info.body.0"] = rec("server-info.body.0", 800, a, "server-info", "server_info")
    srv.registry["messages"]["server-info.body.1"] = rec("server-info.body.1", 800, b, "server-info", "server_info")
    old_thread = Chan(950, owner_id=BOT, name="Quick  Guide", parent_id=900)
    someone_elses = Chan(951, owner_id=7, name="Quick Guide", parent_id=900)
    client.guild.active = [old_thread, someone_elses]
    report = asyncio.run(safety.scan(srv, document(), plan(), "pass-01"))
    assert [i.key for i in report.same] == ["server-info.body.0"]
    assert [i.key for i in report.missing] == ["server-info.body.1"]
    assert [i.message_id for i in report.untracked_posts] == [str(old)]
    assert [i.thread_id for i in report.untracked_threads] == ["950"]
    assert {i.message_id for i in report.delete_messages()} == {str(a), str(old)}


def test_no_prompt_when_nothing_exists(env):
    srv, client = env
    client.channels.update({800: Chan(800), 900: Forum(900)})
    report = asyncio.run(safety.scan(srv, document(), plan(), "pass-01"))
    assert not report.needs_prompt


def test_overwrite_with_delete_clears_records_deletes_posts_and_retires_jobs(env):
    srv, client = env
    info, forum = Chan(800), Forum(900)
    thread = Chan(901, owner_id=BOT, name="Quick Guide", parent_id=900)
    client.channels.update({800: info, 900: forum, 901: thread})
    a = snowflake(5)
    info.messages = [Msg(a, info, "Info A")]
    srv.registry["messages"]["server-info.body.0"] = rec("server-info.body.0", 800, a, "server-info", "server_info")
    srv.registry["anchors"]["server-info"] = {"message_key": "server-info.body.0", "url": "x"}
    srv.registry["destinations"]["policies_quick_guide"] = {"thread_id": "901", "forum_id": "900"}
    srv.persist_registry()
    rx.write_json(rx.JOBS / "6f4c607d1d08425a.json", {"job_id": "6f4c607d1d08425a", "guild_id": str(GUILD),
                                                      "status": "error", "plan_steps": [{"key": "quick-guide.title.0"}]})
    ledger = safety.get_ledger(srv)
    ledger.claim("pass-01", "Pass-01.json", plan())
    report = asyncio.run(safety.scan(srv, document(), plan(), "pass-01"))
    assert report.old_jobs == ["6f4c607d1d08425a (error)"]
    result = asyncio.run(safety.overwrite(srv, report, delete=True))
    assert thread.thread_deleted
    assert info.deleted == [a]
    assert srv.registry["messages"] == {} and srv.registry["anchors"] == {} and srv.registry["destinations"] == {}
    assert json.loads(rx.REGISTRY_PATH.read_text())["messages"] == {}
    assert result["superseded"] == ["6f4c607d1d08425a"]
    assert json.loads((rx.JOBS / "6f4c607d1d08425a.json").read_text())["status"] == "superseded"
    archive = json.loads(Path(result["archive"]).read_text())
    assert "server-info.body.0" in archive["removed_registry_records"]["messages"]
    assert "server-info.body.0" in archive["removed_ledger_records"]
    backup = Path(result["backup"])
    assert json.loads((backup / "published-links.json").read_text())["messages"]
    assert not safety.get_ledger(srv).data["passes"]["pass-01"]["messages"]


def test_overwrite_without_delete_keeps_discord_posts(env):
    srv, client = env
    info = Chan(800)
    client.channels.update({800: info, 900: Forum(900)})
    a = snowflake(6)
    info.messages = [Msg(a, info, "Info A")]
    srv.registry["messages"]["server-info.body.0"] = rec("server-info.body.0", 800, a, "server-info", "server_info")
    report = asyncio.run(safety.scan(srv, document(), plan(), "pass-04"))
    asyncio.run(safety.overwrite(srv, report, delete=False))
    assert info.deleted == []
    assert srv.registry["messages"] == {}


def test_ledger_records_exports_and_survives_other_passes(env):
    srv, client = env
    safety.install(types.SimpleNamespace(tree=types.SimpleNamespace(command=lambda **k: (lambda f: f))), GUILD, srv)
    ledger = safety.get_ledger(srv)
    ledger.claim("pass-04", "Pass-04.json", plan())
    info = Chan(800)
    step = plan().steps[2]
    srv._record_message(step, Msg(snowflake(9), info, "Info A"), "Info A")
    assert "server-info.body.0" in srv.registry["messages"]
    data = ledger.export("pass-04", srv.registry)
    assert data["passes"][0]["documents"][0]["messages"][0]["key"] == "server-info.body.0"
    assert "server-info.body.0" in safety.Ledger.export_csv(data)
    # Claiming another pass leaves pass-04 alone.
    other = Plan(steps=[Step(kind="send", key="lib.body.0", stage="substantive", resource="lib", destination="lib")])
    ledger.claim("pass-05", "Pass-05.json", other)
    assert "server-info.body.0" in ledger.data["passes"]["pass-04"]["messages"]
    on_disk = json.loads((rx.ROOT / "posted-ledger.json").read_text())
    assert on_disk["key_pass"]["server-info.body.0"] == "pass-04"


def test_reset_archives_and_clears_the_ledger(env):
    srv, client = env
    safety.install(types.SimpleNamespace(tree=types.SimpleNamespace(command=lambda **k: (lambda f: f))), GUILD, srv)
    safety.get_ledger(srv).claim("pass-04", "Pass-04.json", plan())
    srv._record_message(plan().steps[2], Msg(snowflake(3), Chan(800), "Info A"), "Info A")
    result = asyncio.run(srv.reset_publication_state())
    assert (Path(result["backup"]) / "posted-ledger.json").exists()
    assert safety.get_ledger(srv).data["passes"] == {}


def test_patcher_inserts_hooks_once(tmp_path):
    import apply_publish_safety as patcher
    original = subprocess.run(["git", "show", "HEAD:rosehaven_extension.py"], cwd=ROOT_DIR,
                              capture_output=True, text=True, check=True).stdout
    if patcher.MARK in original:
        pytest.skip("HEAD already contains the hooks")
    patched = patcher.patch(original)
    assert patched.count("rosy_publish_safety.confirm_publish") == 1
    assert patched.count("rosy_publish_safety.install") == 1
    compile(patched, "rosehaven_extension.py", "exec")
    with pytest.raises(SystemExit):
        patcher.patch(patched)
