"""Offline test: a full export (threads, private threads, forum posts, messages)
produces a readable content index next to the raw archive."""
import asyncio
import json
import sys
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))
import rosy_server_manager as sm  # noqa: E402

GID = "111111111111111111"
CAT, TEXT, FORUM = "222222222222222222", "333333333333333333", "444444444444444444"
POST, PRIV, OLD = "555555555555555555", "666666666666666666", "777777777777777777"


def thread(tid, parent, typ, name, archived=False, tags=()):
    return {"id": tid, "parent_id": parent, "type": typ, "name": name, "guild_id": GID, "owner_id": "9" * 18,
            "message_count": 2, "member_count": 1, "applied_tags": list(tags), "rate_limit_per_user": 0,
            "thread_metadata": {"archived": archived, "locked": False, "auto_archive_duration": 10080,
                                "archive_timestamp": "2026-12-01T00:00:00+00:00",
                                "create_timestamp": "2026-11-01T00:00:00+00:00", "invitable": False}}


class FakeApi:
    async def inventory(self):
        guild = {"id": GID, "name": "Rosehaven", "description": "A test server"}
        roles = [{"id": GID, "name": "@everyone", "permissions": "0", "position": 0, "color": 0,
                  "hoist": False, "mentionable": False, "managed": False}]
        channels = [
            {"id": CAT, "type": 4, "name": "Info", "position": 0, "permission_overwrites": []},
            {"id": TEXT, "type": 0, "name": "rules", "parent_id": CAT, "position": 0, "topic": "Read me first",
             "permission_overwrites": []},
            {"id": FORUM, "type": 15, "name": "library", "parent_id": CAT, "position": 1, "topic": "Forum guidelines here",
             "flags": 16, "permission_overwrites": [],
             "available_tags": [{"id": "888888888888888888", "name": "Guides", "moderated": False, "emoji_name": None}]},
        ]
        return guild, roles, channels, []

    async def call(self, method, route, params=None, **ids):
        if route.endswith("/threads/active"):
            return {"threads": [thread(POST, FORUM, 11, "Writing Guides", tags=["888888888888888888"])]}
        if route.endswith("/archived/public"):
            return {"threads": [thread(OLD, FORUM, 11, "Old Post", archived=True)] if ids["channel_id"] == FORUM else [],
                    "has_more": False}
        if route.endswith("/archived/private"):
            return {"threads": [thread(PRIV, TEXT, 12, "Staff chat", archived=True)], "has_more": False}
        if route == "/channels/{channel_id}/messages/{message_id}":
            return {"id": ids["channel_id"], "content": f"Starter of {ids['channel_id']}", "author": {"id": "1"}, "embeds": []}
        if route == "/channels/{channel_id}/messages":
            if params.get("before"):
                return []
            return [{"id": ids["channel_id"], "content": "hello", "author": {"id": "1"}}]
        raise AssertionError(route)

    async def image(self, e):
        return {}


def test_everything_export_has_content_index(tmp_path):
    job = sm.ExportJob(tmp_path, GID, "abc123def456")
    job.start("", True, True, -1, False, True)
    target = asyncio.run(job.run(FakeApi(), pages=1000))
    assert job.state["status"] == "complete", job.state
    with zipfile.ZipFile(target) as z:
        names = set(z.namelist())
        index = json.loads(z.read("content-index.json"))
        md = z.read("content-index.md").decode()
    assert {"content-index.json", "content-index.md"} <= names
    rules, library = index["categories"][0]["channels"]
    assert rules["description"] == "Read me first"
    assert [t["name"] for t in rules["threads"]] == ["Staff chat"]
    assert rules["threads"][0]["type"] == "private_thread"
    assert library["forum"]["guidelines"] == "Forum guidelines here"
    assert library["forum"]["require_tag"] is True
    posts = {t["name"]: t for t in library["threads"]}
    assert posts["Writing Guides"]["type"] == "forum_post"
    assert posts["Writing Guides"]["applied_tags"] == ["Guides"]
    assert posts["Old Post"]["archived"] is True
    assert posts["Writing Guides"]["starter"]["content"].startswith("Starter of")
    assert index["counts"]["private_threads"] == 1 and index["counts"]["forum_posts"] == 2
    assert "Read me first" in md and "Writing Guides [Guides]" in md
