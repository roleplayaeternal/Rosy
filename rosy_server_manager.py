"""Rosy server manager: versioned, non-destructive Discord configuration projects.

Discord transport is isolated from planning and journaling for offline tests.
No destructive guild object deletion or archived message replay is implemented.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

LOG = logging.getLogger("rosy-server-manager")
FORMAT = "rosy-server-template"
VERSION = 1
REASON = "Rosy server configuration project"
ROOT = Path(os.getenv("ROSY_SERVER_MANAGER_DIRECTORY", "server_manager_state")).resolve()
KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}\Z")
SNOW = re.compile(r"[0-9]{15,22}\Z")
CHANNEL_TYPES = {0, 2, 4, 5, 13, 15, 16}
THREAD_TYPES = {10, 11, 12}
FORUM_TYPES = {15, 16}
MAX_UPLOAD = 64 * 1024 * 1024
MAX_TEMPLATE = 128 * 1024 * 1024
MAX_ASSET = 10 * 1024 * 1024
ROLE_FIELDS = set("name permissions color colors hoist mentionable icon unicode_emoji".split())
CHANNEL_FIELDS = {
    0: set("name topic nsfw rate_limit_per_user default_auto_archive_duration default_thread_rate_limit_per_user parent_id permission_overwrites position".split()),
    5: set("name topic nsfw rate_limit_per_user default_auto_archive_duration default_thread_rate_limit_per_user parent_id permission_overwrites position".split()),
    2: set("name bitrate user_limit rtc_region video_quality_mode nsfw rate_limit_per_user parent_id permission_overwrites position".split()),
    13: set("name bitrate user_limit rtc_region video_quality_mode nsfw rate_limit_per_user parent_id permission_overwrites position".split()),
    4: set("name permission_overwrites position".split()),
    15: set("name topic nsfw rate_limit_per_user default_auto_archive_duration default_thread_rate_limit_per_user parent_id permission_overwrites position available_tags default_reaction_emoji default_sort_order default_forum_layout flags".split()),
    16: set("name topic nsfw rate_limit_per_user default_auto_archive_duration default_thread_rate_limit_per_user parent_id permission_overwrites position available_tags default_reaction_emoji default_sort_order flags".split()),
}
THREAD_FIELDS = set("name rate_limit_per_user auto_archive_duration archived locked invitable applied_tags".split())
GUILD_FIELDS = set("name description verification_level default_message_notifications explicit_content_filter afk_channel_id afk_timeout system_channel_id system_channel_flags rules_channel_id public_updates_channel_id preferred_locale premium_progress_bar_enabled safety_alerts_channel_id".split())
EMOJI_FIELDS = {"name", "roles", "image"}
KINDS = {"role", "channel", "thread", "emoji", "guild"}
MISSING = object()


class ManagerError(ValueError):
    pass


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def atomic(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def identifier(value, label="key"):
    if not isinstance(value, str) or not KEY.fullmatch(value) or value in {".", ".."}:
        raise ManagerError(f"Invalid {label}: {value!r}")
    return value


def path_key(value, label="name"):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value) or value.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise ManagerError(f"Invalid {label}; use letters, digits, hyphens and underscores")
    return value


def sid(value):
    if isinstance(value, bool) or not SNOW.fullmatch(str(value)):
        raise ManagerError(f"Expected Discord ID, got {value!r}")
    return str(value)


def ref(key):
    return {"ref": key}


def refs(value):
    if isinstance(value, dict):
        if set(value) == {"ref"}:
            yield identifier(value["ref"], "reference")
        elif set(value) in ({"tag", "forum"}, {"tag", "forum", "source_id"}):
            yield identifier(value["forum"], "forum reference")
        else:
            for v in value.values():
                yield from refs(v)
    elif isinstance(value, list):
        for v in value:
            yield from refs(v)


def pick(raw, fields):
    return {k: copy.deepcopy(v) for k, v in raw.items() if k in fields}


def permission_value(value, flags):
    if isinstance(value, list):
        bits = 0
        for name in value:
            if not isinstance(name, str) or name not in flags:
                raise ManagerError(f"Unknown permission: {name!r}")
            bits |= flags[name]
        return str(bits)
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]{1,30}", str(value)):
        raise ManagerError("Permissions must be unsigned decimal strings or lists of permission names")
    return str(int(value))


def canon_overwrites(rows):
    return sorted([{"id": str(x["id"]), "type": int(x["type"]), "allow": str(int(x.get("allow", 0))),
                    "deny": str(int(x.get("deny", 0)))} for x in rows], key=lambda x: (x["type"], x["id"]))


def overwrite_patch(existing, requested, mode, flags):
    """Merge by (target type, ID); named tri-state changes preserve all other bits."""
    if mode not in {"merge", "replace"}:
        raise ManagerError("overwrite_mode must be merge or replace")
    result = {(r["type"], r["id"]): r for r in canon_overwrites(existing)} if mode == "merge" else {}
    seen = set()
    for x in requested:
        if not isinstance(x, dict) or set(x) - {"id", "type", "allow", "deny", "set", "remove"}:
            raise ManagerError("Invalid permission overwrite fields")
        i, t = sid(x["id"]), x.get("type", 0)
        if t not in (0, 1) or isinstance(t, bool) or (t, i) in seen:
            raise ManagerError("Duplicate or invalid overwrite target")
        seen.add((t, i))
        k = (t, i)
        if x.get("remove") is True:
            if set(x) & {"allow", "deny", "set"}:
                raise ManagerError("remove cannot be combined with permission values")
            result.pop(k, None)
            continue
        old = result.get(k, {"id": i, "type": t, "allow": "0", "deny": "0"})
        a = int(permission_value(x.get("allow", old["allow"]), flags))
        d = int(permission_value(x.get("deny", old["deny"]), flags))
        if "set" in x:
            if set(x) & {"allow", "deny"} or not isinstance(x["set"], dict):
                raise ManagerError("Use either set or allow/deny, not both")
            for name, state in x["set"].items():
                bit = int(permission_value([name], flags))
                if state not in ("allow", "deny", "inherit"):
                    raise ManagerError(f"Invalid permission state for {name}: {state!r}")
                a &= ~bit
                d &= ~bit
                if state == "allow":
                    a |= bit
                elif state == "deny":
                    d |= bit
        if a & d:
            raise ManagerError("The same permission cannot be both allowed and denied")
        result[k] = {"id": i, "type": t, "allow": str(a), "deny": str(d)}
    if len(result) > 100:
        raise ManagerError("Discord permits at most 100 permission overwrites per channel")
    return canon_overwrites(result.values())


def role_color(v):
    if isinstance(v, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", v):
        return int(v[1:], 16)
    if type(v) is int and 0 <= v <= 0xFFFFFF:
        return v
    raise ManagerError(f"Invalid role color {v!r}; use #RRGGBB or integer")


def normalize_object(obj, source=None):
    if not isinstance(obj, dict):
        raise ManagerError("Every object must be a JSON object")
    o = copy.deepcopy(obj)
    unknown = set(o) - {"key", "kind", "module", "source_id", "source_guild_id", "target_id", "mode", "type", "settings", "overwrite_mode", "sync_permissions", "position", "parent", "starter", "metadata", "tag_keys", "depends_on", "asset", "everyone"}
    if unknown:
        raise ManagerError(f"{o.get('key')}: unknown object fields {sorted(unknown)}")
    identifier(o.get("key"))
    if o.get("kind") not in KINDS:
        raise ManagerError(f"{o['key']}: unsupported kind")
    o.setdefault("module", "default")
    identifier(o["module"], "module")
    o.setdefault("mode", "upsert")
    if o["mode"] not in ("upsert", "bind", "create", "update"):
        raise ManagerError(f"{o['key']}: invalid mode")
    if source and "source_guild_id" not in o:
        o["source_guild_id"] = source
    for k in ("source_id", "source_guild_id", "target_id"):
        if k in o:
            o[k] = sid(o[k])
    o.setdefault("settings", {})
    if not isinstance(o["settings"], dict):
        raise ManagerError(f"{o['key']}: settings must be an object")
    k, t = o["kind"], o.get("type")
    if k == "channel" and t not in CHANNEL_TYPES or k == "thread" and t not in THREAD_TYPES:
        raise ManagerError(f"{o['key']}: specify supported numeric Discord channel/thread type")
    fields = {"role": ROLE_FIELDS, "guild": GUILD_FIELDS, "emoji": EMOJI_FIELDS, "thread": THREAD_FIELDS}.get(k, CHANNEL_FIELDS.get(t, set()))
    if set(o["settings"]) - fields:
        raise ManagerError(f"{o['key']}: unsupported settings {sorted(set(o['settings']) - fields)}")
    if "position" in o and (k not in {"role", "channel"} or type(o["position"]) is not int or o["position"] < 0):
        raise ManagerError(f"{o['key']}: invalid position")
    if "position" in o["settings"]:
        o["position"] = o["settings"].pop("position")
        if type(o["position"]) is not int or o["position"] < 0:
            raise ManagerError("Invalid position")
    if o.get("overwrite_mode", "merge") not in {"merge", "replace"}:
        raise ManagerError("Invalid overwrite_mode")
    if "sync_permissions" in o and (k != "channel" or t == 4 or type(o["sync_permissions"]) is not bool or (o["sync_permissions"] and "permission_overwrites" in o["settings"])):
        raise ManagerError("sync_permissions must be a channel boolean, without explicit overwrites when true")
    if "permission_overwrites" in o["settings"] and not isinstance(o["settings"]["permission_overwrites"], list):
        raise ManagerError("permission_overwrites must be an array")
    if o.get("everyone") and k != "role":
        raise ManagerError("everyone is only valid on a role")
    if "depends_on" in o and not isinstance(o["depends_on"], list):
        raise ManagerError("depends_on must be an array")
    for d in o.get("depends_on", []):
        identifier(d, "dependency")
    return o


def dependencies(o):
    # metadata is archival, not executable.
    return set(o.get("depends_on", [])) | set(refs(o["settings"])) | set(refs(o.get("parent"))) | set(refs(o.get("starter")))


def ordered(objects, keys):
    result, visiting, done = [], set(), set()
    def visit(k):
        if k in done:
            return
        if k in visiting:
            raise ManagerError(f"Circular dependency at {k}")
        if k not in objects:
            raise ManagerError(f"Unknown dependency {k}")
        visiting.add(k)
        for d in sorted(dependencies(objects[k])):
            if d in keys:
                visit(d)
            elif d not in objects:
                raise ManagerError(f"Unknown dependency {d}")
        visiting.remove(k)
        done.add(k)
        result.append(k)
    rank = {"role": 0, "emoji": 1, "channel": 2, "thread": 3, "guild": 4}
    for key in sorted(keys, key=lambda k: (rank[objects[k]["kind"]], objects[k].get("position", 0), k)):
        visit(key)
    return result


def validate(doc):
    if not isinstance(doc, dict) or doc.get("format") != FORMAT or doc.get("schema_version") != VERSION:
        raise ManagerError("Expected rosy-server-template schema_version 1")
    if not isinstance(doc.get("objects"), list):
        raise ManagerError("objects must be an array")
    source = sid(doc["source_guild_id"]) if doc.get("source_guild_id") else None
    out = {}
    for row in doc["objects"]:
        o = normalize_object(row, source)
        if o["key"] in out:
            raise ManagerError(f"Duplicate object key {o['key']}")
        out[o["key"]] = o
    ordered(out, set(out))
    return out


def template(objects, **extra):
    return {"format": FORMAT, "schema_version": VERSION, **extra, "objects": list(objects)}


def read_upload(data, filename):
    if len(data) > MAX_UPLOAD:
        raise ManagerError("Upload exceeds 64 MiB; use local staging for larger templates")
    if filename.lower().endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [i for i in z.infolist() if i.filename == "template.json"]
            if len(names) != 1 or names[0].file_size > MAX_TEMPLATE:
                raise ManagerError("ZIP must contain one root template.json below 128 MiB")
            # Only read the template; never extract arbitrary ZIP paths or replay archive contents.
            with z.open(names[0]) as f:
                data = f.read(MAX_TEMPLATE + 1)
    if len(data) > MAX_TEMPLATE:
        raise ManagerError("Template too large")
    return json.loads(data.decode("utf-8-sig"))


def convert_snapshot(gid, guild, roles, channels, emojis=(), threads=(), scope=None, image_data=None, include_private=False):
    """Convert raw Discord snapshots (or legacy structure export) to portable template.
    Role/member overwrites are retained; member overwrites are same-guild only unless explicitly edited.
    """
    gid = str(gid)
    image_data = image_data or {}
    roles, channels, emojis, threads = list(roles), list(channels), list(emojis), list(threads)
    channelmap = {str(c["id"]): c for c in channels}
    threadmap = {str(t["id"]): t for t in threads if include_private or t.get("type") != 12}
    allowed = set(channelmap) | set(threadmap)
    if scope:
        scope = str(scope)
        if scope not in allowed:
            raise ManagerError(f"Scope {scope} is not an accessible exported channel/thread")
        allowed = {scope}
        if scope in channelmap and channelmap[scope].get("type") == 4:
            allowed |= {i for i, c in channelmap.items() if str(c.get("parent_id")) == scope}
        allowed |= {i for i, t in threadmap.items() if str(t.get("parent_id")) in allowed}
        # Parent references are exported as bind-only dependencies when outside scope.
    idmap = {str(r["id"]): ("everyone" if str(r["id"]) == gid else "role_" + str(r["id"])) for r in roles}
    idmap.update({i: "channel_" + i for i in channelmap})
    idmap.update({i: "thread_" + i for i in threadmap})
    idmap.update({str(e["id"]): "emoji_" + str(e["id"]) for e in emojis})
    def link(v):
        return ref(idmap[str(v)]) if str(v) in idmap else v
    def emoji_fields(raw):
        return {"emoji_id": link(raw.get("emoji_id")), "emoji_name": raw.get("emoji_name")}
    result = []
    for r in roles:
        i = str(r["id"])
        s = pick(r, ROLE_FIELDS - {"icon"})
        # colors supersedes the deprecated single color field if present.
        if s.get("colors") is not None:
            s.pop("color", None)
        if i == gid:
            s = pick(r, {"permissions"})
        managed = bool(r.get("managed"))
        mode = "bind" if managed or scope else "upsert"
        o = {"key": idmap[i], "kind": "role", "module": "roles", "source_id": i, "mode": mode,
             "settings": {} if mode == "bind" else s, "metadata": pick(r, {"name", "managed", "tags", "icon", "flags", "position"})}
        if i == gid:
            o["everyone"] = True
        elif not managed and not scope:
            o["position"] = int(r.get("position", 0))
        result.append(o)
    for e in emojis:
        i = str(e["id"])
        mode = "bind" if e.get("managed") or scope else "upsert"
        o = {"key": idmap[i], "kind": "emoji", "module": "emojis", "source_id": i, "mode": mode,
             "settings": {} if mode == "bind" else {"name": e["name"], "roles": [link(r) for r in e.get("roles", [])]},
             "metadata": pick(e, {"name", "animated", "managed", "available"})}
        if i in image_data and mode != "bind":
            o["asset"] = image_data[i]
        result.append(o)
    needed = set(allowed)
    for i in list(allowed):
        parent = (channelmap.get(i) or threadmap.get(i) or {}).get("parent_id")
        while parent and str(parent) in channelmap and str(parent) not in needed:
            needed.add(str(parent))
            parent = channelmap[str(parent)].get("parent_id")
    tagmaps = {}
    for i, c in channelmap.items():
        if i not in needed or c.get("type") not in CHANNEL_TYPES:
            continue
        t = c["type"]
        mode = "upsert" if i in allowed else "bind"
        s = pick(c, CHANNEL_FIELDS[t] - {"position"})
        if "parent_id" in s:
            s["parent_id"] = link(s["parent_id"])
        if "permission_overwrites" in s:
            s["permission_overwrites"] = [{"id": link(x["id"]) if int(x["type"]) == 0 else str(x["id"]), "type": int(x["type"]), "allow": str(x["allow"]), "deny": str(x["deny"])} for x in s["permission_overwrites"]]
        if "available_tags" in s:
            tagmaps[i] = {str(x["id"]): x["name"] for x in s["available_tags"]}
            s["available_tags"] = [{"source_id": str(x["id"]), "name": x["name"], "moderated": x.get("moderated", False), **emoji_fields(x)} for x in s["available_tags"]]
        if s.get("default_reaction_emoji"):
            s["default_reaction_emoji"] = emoji_fields(s["default_reaction_emoji"])
        parent = channelmap.get(str(c.get("parent_id")))
        synced = parent is not None and canon_overwrites(c.get("permission_overwrites", [])) == canon_overwrites(parent.get("permission_overwrites", []))
        if synced:
            s.pop("permission_overwrites", None)
        o = {"key": idmap[i], "kind": "channel", "type": t, "module": "category_" + str(c.get("parent_id") or i) if t == 4 or c.get("parent_id") else "uncategorized", "source_id": i, "mode": mode,
             "settings": s if mode != "bind" else {}, "metadata": pick(c, {"name", "flags", "last_message_id", "last_pin_timestamp"})}
        if mode != "bind":
            o["overwrite_mode"] = "replace"
            o["position"] = int(c.get("position", 0))
            if synced:
                o["sync_permissions"] = True
        result.append(o)
    for i, t in threadmap.items():
        if i not in allowed:
            continue
        p = str(t["parent_id"])
        if p not in idmap:
            continue
        s = pick(t, THREAD_FIELDS)
        s.update(pick(t.get("thread_metadata", {}), THREAD_FIELDS))
        if "applied_tags" in s:
            s["applied_tags"] = [{"tag": tagmaps[p][str(x)], "forum": idmap[p], "source_id": str(x)} if str(x) in tagmaps.get(p, {}) else str(x) for x in s["applied_tags"]]
        o = {"key": idmap[i], "kind": "thread", "type": t["type"], "module": "threads_" + p, "source_id": i, "parent": ref(idmap[p]), "settings": s,
             "metadata": pick(t, {"owner_id", "message_count", "member_count", "total_message_sent", "last_message_id", "thread_metadata", "flags", "member"})}
        result.append(o)
    if not scope and guild:
        s = pick(guild, GUILD_FIELDS)
        for k in list(s):
            if k.endswith("_channel_id") and s[k] is not None:
                s[k] = link(s[k])
        result.append({"key": "server", "kind": "guild", "module": "server", "source_id": gid, "settings": s,
                       "metadata": pick(guild, {"features", "icon", "banner", "splash", "discovery_splash", "premium_tier", "vanity_url_code"})})
    if scope:
        by_key = {o["key"]: o for o in result}
        keys = {o["key"] for o in result if o.get("mode", "upsert") != "bind"}
        queue = list(keys)
        while queue:
            for d in dependencies(by_key[queue.pop()]):
                if d not in keys and d in by_key:
                    keys.add(d)
                    queue.append(d)
        result = [o for o in result if o["key"] in keys]
    return template(result, source_guild_id=gid, captured_utc=now(), scope=scope or "server")


def from_legacy(doc):
    if doc.get("format") == "rosehaven-server-structure-v1":
        return convert_snapshot(sid(doc["guild_id"]), {}, doc["roles"], doc["categories"] + doc["channels"])
    return doc


class Project:
    def __init__(self, root, gid, name):
        self.gid, self.name = sid(gid), path_key(name, "project name")
        self.path = Path(root) / self.gid / "projects" / self.name
        self.state_path = self.path / "state.json"
        self.state = load(self.state_path) if self.state_path.exists() else {"guild_id": self.gid, "revision": 0, "bindings": {}, "pending": {}, "applied": {}, "active_plan": None}
        revision = self.state["revision"]
        self.objects = validate(load(self.path / "revisions" / f"{revision:06d}.json")) if revision else {}

    def save(self):
        atomic(self.state_path, self.state)

    def stage(self, doc, replace=False):
        doc = from_legacy(doc)
        # Validate merged document, so a tiny patch can reference a key in an earlier revision.
        if doc.get("format") != FORMAT or doc.get("schema_version") != VERSION or not isinstance(doc.get("objects"), list):
            raise ManagerError("Expected a Rosy template or legacy structure export")
        merged = {} if replace else copy.deepcopy(self.objects)
        seen = set()
        for raw in doc["objects"]:
            o = normalize_object(raw, doc.get("source_guild_id"))
            if o["key"] in seen:
                raise ManagerError("Duplicate key in incoming revision")
            seen.add(o["key"])
            old = merged.get(o["key"])
            if old:
                for field in ("source_id", "source_guild_id", "target_id", "everyone"):
                    if field not in o and field in old:
                        o[field] = old[field]
            if old and (old["kind"] != o["kind"] or old.get("type") != o.get("type")):
                raise ManagerError(f"Cannot change kind/type of bound reference {o['key']}")
            merged[o["key"]] = o
        validate(template(merged.values()))
        # Pending creates survive all revisions; require explicit binding before proceeding.
        revision = self.state["revision"] + 1
        atomic(self.path / "revisions" / f"{revision:06d}.json", template(merged.values(), target_guild_id=self.gid))
        self.objects = merged
        self.state.update(revision=revision, active_plan=None)
        self.save()
        return revision

    def target(self, o):
        key = o["key"]
        bound = self.state["bindings"].get(key)
        explicit = o.get("target_id")
        if bound and explicit and bound != explicit:
            raise ManagerError(f"{key}: target_id conflicts with saved binding; use server_bind")
        if bound:
            return bound
        if o["kind"] == "guild" or o.get("everyone"):
            return self.gid
        if explicit:
            return explicit
        if o.get("mode") != "create" and o.get("source_guild_id") == self.gid:
            return o.get("source_id")
        return None

    def plan_path(self, plan_id):
        return self.path / "plans" / (path_key(plan_id, "plan ID") + ".json")

    def log(self, record):
        self.path.mkdir(parents=True, exist_ok=True)
        with (self.path / "operations.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"utc": now(), **record}, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())


class Backend:
    def __init__(self, client, gid):
        import discord
        from discord.http import Route
        self.client, self.gid, self.Route = client, sid(gid), Route
        self.flags = discord.Permissions.VALID_FLAGS
        self.cache = None

    async def call(self, method, path, *, body=None, params=None, **ids):
        args = {"guild_id": self.gid, **ids}
        kw = {}
        if body is not None:
            kw["json"] = body
        if params is not None:
            kw["params"] = params
        if method != "GET":
            kw["reason"] = REASON
        return await self.client.http.request(self.Route(method, path, **args), **kw)

    async def inventory(self):
        g = await self.call("GET", "/guilds/{guild_id}", params={"with_counts": "true"})
        roles = await self.call("GET", "/guilds/{guild_id}/roles")
        channels = await self.call("GET", "/guilds/{guild_id}/channels")
        emojis = await self.call("GET", "/guilds/{guild_id}/emojis")
        return g, roles, channels, emojis

    async def prime(self):
        g, r, c, e = await self.inventory()
        self.cache = {"guild": {self.gid: g}, "role": {str(x["id"]): x for x in r}, "channel": {str(x["id"]): x for x in c}, "emoji": {str(x["id"]): x for x in e}, "thread": {}}

    async def authorize(self, requester):
        g = await self.call("GET", "/guilds/{guild_id}")
        rs = {str(r["id"]): int(r["permissions"]) for r in await self.call("GET", "/guilds/{guild_id}/roles")}
        for uid in (sid(requester), sid(self.client.user.id)):
            m = await self.call("GET", "/guilds/{guild_id}/members/{user_id}", user_id=uid)
            if uid != str(g["owner_id"]) and not (rs.get(self.gid, 0) & 8 or any(rs.get(str(x), 0) & 8 for x in m.get("roles", []))):
                raise ManagerError("Requester and Rosy must both currently have Administrator")

    async def get(self, kind, i):
        if i is None:
            return None
        i = sid(i)
        if self.cache is not None:
            if i in self.cache.get(kind, {}):
                return self.cache[kind][i]
            if kind in {"guild", "role", "emoji"}:
                return None
        try:
            if kind == "guild":
                if i != self.gid:
                    raise ManagerError("Wrong guild")
                return await self.call("GET", "/guilds/{guild_id}")
            if kind == "role":
                return next((x for x in await self.call("GET", "/guilds/{guild_id}/roles") if str(x["id"]) == i), None)
            if kind == "emoji":
                return next((x for x in await self.call("GET", "/guilds/{guild_id}/emojis") if str(x["id"]) == i), None)
            c = await self.call("GET", "/channels/{channel_id}", channel_id=i)
            if str(c.get("guild_id")) != self.gid:
                raise ManagerError(f"Channel {i} is outside this server")
            if self.cache is not None:
                self.cache[kind][i] = c
            return c
        except Exception as e:
            if getattr(e, "status", None) == 404:
                return None
            raise

    async def write(self, o, target, payload, parent=None):
        kind = o["kind"]
        if target:
            if kind == "role":
                return await self.call("PATCH", "/guilds/{guild_id}/roles/{role_id}", body=payload, role_id=target)
            if kind == "emoji":
                return await self.call("PATCH", "/guilds/{guild_id}/emojis/{emoji_id}", body=payload, emoji_id=target)
            if kind == "guild":
                return await self.call("PATCH", "/guilds/{guild_id}", body=payload)
            return await self.call("PATCH", "/channels/{channel_id}", body=payload, channel_id=target)
        if kind == "role":
            return await self.call("POST", "/guilds/{guild_id}/roles", body=payload)
        if kind == "emoji":
            return await self.call("POST", "/guilds/{guild_id}/emojis", body=payload)
        if kind == "channel":
            return await self.call("POST", "/guilds/{guild_id}/channels", body={"type": o["type"], **payload})
        if kind == "thread":
            return await self.call("POST", "/channels/{channel_id}/threads", channel_id=parent, body=payload)
        raise ManagerError("Cannot create another guild")

    async def position(self, kind, target, position):
        route = "/guilds/{guild_id}/roles" if kind == "role" else "/guilds/{guild_id}/channels"
        await self.call("PATCH", route, body=[{"id": target, "position": position}])

    async def image(self, emoji):
        ext = "gif" if emoji.get("animated") else "png"
        # Only fixed Discord CDN endpoint, no arbitrary URL fetches.
        url = f"https://cdn.discordapp.com/emojis/{sid(emoji['id'])}.{ext}?size=128&quality=lossless"
        import aiohttp
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.get(url, allow_redirects=False) as response:
                response.raise_for_status()
                data = await response.content.read(256 * 1024 + 1)
        if len(data) > 256 * 1024:
            raise ManagerError("Emoji exceeds Discord's 256 KiB upload limit")
        return f"data:image/{ext};base64," + base64.b64encode(data).decode("ascii")


def typecheck(o, raw):
    if raw is None:
        return
    if o["kind"] in {"channel", "thread"} and raw.get("type") != o["type"]:
        raise ManagerError(f"{o['key']}: existing channel type differs; conversion is not automatic")
    if o["kind"] == "role" and raw.get("managed") and o["mode"] != "bind":
        raise ManagerError(f"{o['key']}: managed role must be bind-only")


async def resolve(value, project, api, *, allow_future=False):
    if isinstance(value, dict):
        if set(value) == {"ref"}:
            k = value["ref"]
            if k not in project.objects:
                raise ManagerError(f"Missing reference {k}")
            target = project.target(project.objects[k])
            if not target:
                if allow_future:
                    return value
                raise ManagerError(f"Unbound reference {k}")
            return target
        if set(value) in ({"tag", "forum"}, {"tag", "forum", "source_id"}):
            target = project.target(project.objects[value["forum"]])
            if not target:
                if allow_future:
                    return value
                raise ManagerError("Unbound forum for tag")
            forum = await api.get("channel", target)
            tags = (forum or {}).get("available_tags", [])
            matches = [str(x["id"]) for x in tags if value.get("source_id") and str(x["id"]) == str(value["source_id"])]
            if not matches:
                matches = [str(x["id"]) for x in tags if x["name"] == value["tag"]]
            if len(matches) != 1:
                if allow_future:
                    return value
                raise ManagerError(f"Tag {value['tag']!r} missing or ambiguous in forum {target}")
            return matches[0]
        return {k: await resolve(v, project, api, allow_future=allow_future) for k, v in value.items()}
    if isinstance(value, list):
        return [await resolve(v, project, api, allow_future=allow_future) for v in value]
    return value


def visible(raw, field):
    if raw is None:
        return None
    if field in {"archived", "locked", "auto_archive_duration", "invitable"}:
        return raw.get("thread_metadata", {}).get(field)
    if field == "permission_overwrites":
        return canon_overwrites(raw.get(field, []))
    if field == "roles":
        return sorted(str(x) for x in raw.get(field, []))
    return raw.get(field)


def diff_values(raw, payload):
    changed = {}
    for k, v in payload.items():
        before = visible(raw, k)
        if k == "permission_overwrites":
            v = canon_overwrites(v)
        if k == "roles":
            v = sorted(v)
        if v != before:
            changed[k] = {"before": before, "after": v}
    return changed


def safe_image(data):
    if not isinstance(data, str) or not re.fullmatch(r"data:image/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+", data):
        raise ManagerError("Image must be an inline base64 data URI")
    if len(data) > MAX_ASSET * 2:
        raise ManagerError("Image too large")
    try:
        b = base64.b64decode(data.split(",", 1)[1], validate=True)
    except Exception as exc:
        raise ManagerError("Invalid image encoding") from exc
    if len(b) > MAX_ASSET:
        raise ManagerError("Image too large")
    return data


async def payload_for(project, api, o, raw, *, future=False):
    s = await resolve(o["settings"], project, api, allow_future=future)
    kind = o["kind"]
    if "permissions" in s:
        s["permissions"] = permission_value(s["permissions"], api.flags)
    if "color" in s:
        s["color"] = role_color(s["color"])
    if "colors" in s:
        if not isinstance(s["colors"], dict) or "primary_color" not in s["colors"] or set(s["colors"]) - {"primary_color", "secondary_color", "tertiary_color"}:
            raise ManagerError("colors requires primary_color and optional secondary/tertiary_color")
        s["colors"] = {k: None if v is None else role_color(v) for k, v in s["colors"].items()}
    if kind == "role" and not raw:
        s.setdefault("permissions", "0")
    if kind == "role" and (o.get("everyone") or (raw and str(raw.get("id")) == project.gid)) and set(s) - {"permissions"}:
        raise ManagerError("@everyone may only receive permission settings")
    if kind == "role" and "icon" in s and s["icon"] is not None:
        safe_image(s["icon"])
    if kind == "emoji":
        if raw:
            # Existing emoji image cannot be edited by Discord.
            if "image" in s:
                raise ManagerError("Cannot replace an existing emoji image; create a new emoji key")
        else:
            s["image"] = safe_image(s.get("image", o.get("asset")))
            if len(base64.b64decode(s["image"].split(",",1)[1])) > 256 * 1024:
                raise ManagerError("Emoji image exceeds 256 KiB")
    if "available_tags" in s:
        if not isinstance(s["available_tags"], list) or len(s["available_tags"]) > 20:
            raise ManagerError("Forum tags must be a list of at most 20 tags")
        tags = []
        old = (raw or {}).get("available_tags", [])
        for t in s["available_tags"]:
            if not isinstance(t, dict) or set(t) - {"source_id", "id", "name", "moderated", "emoji_id", "emoji_name"} or not isinstance(t.get("name"), str) or len(t["name"]) > 20:
                raise ManagerError("Invalid forum tag")
            row = pick(t, {"name", "moderated", "emoji_id", "emoji_name"})
            old_id = t.get("id") or (t.get("source_id") if o.get("source_guild_id") == project.gid else None)
            matches = [x for x in old if (str(x["id"]) == str(old_id) if old_id else x["name"] == t["name"])]
            if len(matches) > 1:
                raise ManagerError(f"Ambiguous forum tag {t['name']}")
            if matches:
                row["id"] = str(matches[0]["id"])
            tags.append(row)
        s["available_tags"] = tags
    if kind == "thread":
        if o["type"] != 12:
            s.pop("invitable", None)
        if "applied_tags" in s and len(s["applied_tags"]) > 5:
            raise ManagerError("A forum post can have at most 5 applied tags")
    if kind == "channel" and o.get("sync_permissions"):
        p = s.get("parent_id", (raw or {}).get("parent_id"))
        if not p:
            raise ManagerError("Cannot sync without a category parent")
        if isinstance(p, dict) and future:
            s["permission_overwrites"] = p
        else:
            parent = await api.get("channel", p)
            if not parent or parent.get("type") != 4:
                raise ManagerError("Permission sync requires a category")
            s["permission_overwrites"] = canon_overwrites(parent.get("permission_overwrites", []))
    elif "permission_overwrites" in s:
        rows = s["permission_overwrites"]
        if not (future and list(refs(rows))):
            # Member-specific grants are not portable automatically.
            if o.get("source_guild_id") and o["source_guild_id"] != project.gid and any(r.get("type") == 1 for r in rows):
                raise ManagerError("Cross-server member overwrites must be removed or explicitly rewritten in a target-server patch")
            s["permission_overwrites"] = overwrite_patch((raw or {}).get("permission_overwrites", []), rows, o.get("overwrite_mode", "merge"), api.flags)
    if raw and kind == "thread" and "parent_id" in s:
        raise ManagerError("Threads cannot be moved")
    if not raw and kind != "guild" and not s.get("name"):
        raise ManagerError("Creating an object requires settings.name")
    return s


def object_snapshot(raw, fields):
    return {k: visible(raw, k) for k in fields}


async def make_plan(project, api, selection=""):
    if not project.objects:
        raise ManagerError("Stage a template first")
    if hasattr(api, "prime"):
        await api.prime()
    objects = project.objects
    selected = {k for k, o in objects.items() if not selection or k == selection or o["module"] == selection}
    if not selected:
        raise ManagerError(f"No module or key matches {selection!r}")
    # Resolve only missing dependency objects; existing dependencies are validated, not edited implicitly.
    required = set(selected)
    todo = list(selected)
    while todo:
        k = todo.pop()
        for d in dependencies(objects[k]):
            if d not in required and not project.target(objects[d]):
                required.add(d)
                todo.append(d)
    sequence = ordered(objects, required)
    ops, errors, warnings = [], [], []
    targets, live_positions = {}, {}
    for k in sequence:
        o = objects[k]
        if k in project.state["pending"]:
            errors.append(f"{k}: uncertain earlier creation; bind its actual ID or explicitly clear pending after checking")
            continue
        try:
            target = project.target(o)
            raw = await api.get(o["kind"], target) if target else None
            if target and raw is None:
                raise ManagerError("Bound/source object is missing; no silent recreation")
            if target:
                pair = (o["kind"], target)
                if pair in targets:
                    raise ManagerError(f"Two selected keys target the same object: {targets[pair]} and {k}")
                targets[pair] = k
            typecheck(o, raw)
            live_positions[k] = (raw or {}).get("position")
            if o["mode"] == "bind" and not raw:
                raise ManagerError("Bind-only object needs a target ID")
            if o["mode"] == "update" and not raw:
                raise ManagerError("Update-only object needs a target ID")
            if o["mode"] == "bind":
                ops.append({"key": k, "action": "bind", "target": target, "status": "ready", "before": {}, "preview": {}, "access": False})
                continue
            for d in dependencies(o):
                dep = objects[d]
                dt = project.target(dep)
                if dt:
                    actual = await api.get(dep["kind"], dt)
                    if not actual:
                        raise ManagerError(f"Missing dependency {d}")
                    typecheck(dep, actual)
                elif d not in required:
                    raise ManagerError(f"Unresolved dependency {d}")
            payload = await payload_for(project, api, o, raw, future=True)
            unresolved = bool(list(refs(payload)))
            # Forum creation requires explicit starter; private threads do not replay member lists.
            if not raw and o["kind"] == "thread":
                if not o.get("parent"):
                    raise ManagerError("Thread creation requires parent reference")
                p = await resolve(o["parent"], project, api, allow_future=True)
                parent_obj = objects.get(o["parent"].get("ref")) if isinstance(o["parent"], dict) else None
                parent_raw = None if isinstance(p, dict) else await api.get("channel", p)
                pt = (parent_raw or parent_obj or {}).get("type")
                if pt in FORUM_TYPES:
                    starter = o.get("starter")
                    if not isinstance(starter, dict) or set(starter) - {"content", "embeds"} or not (starter.get("content") or starter.get("embeds")):
                        raise ManagerError("New forum post needs explicit starter.content or embeds; archived messages are not silently republished")
                    if "content" in starter and (not isinstance(starter["content"], str) or len(starter["content"].encode("utf-16-le")) // 2 > 2000):
                        raise ManagerError("Forum starter content exceeds Discord's 2000 character limit")
                    if "embeds" in starter and (not isinstance(starter["embeds"], list) or len(starter["embeds"]) > 10):
                        raise ManagerError("Forum starter embeds must be a list of up to 10 embeds")
            # Existing changes with unresolved refs are evaluated on apply; record the old values now.
            changes = ({k1: {"before": visible(raw, k1), "after": v} for k1, v in payload.items()} if unresolved else diff_values(raw, payload)) if raw else {k1: {"before": None, "after": v} for k1, v in payload.items()}
            access = (not raw and o["kind"] in {"channel", "role", "thread"}) or bool(set(changes) & {"permissions", "permission_overwrites", "parent_id", "nsfw", "available_tags", "locked", "archived", "invitable", "roles", "verification_level", "explicit_content_filter"})
            if o.get("sync_permissions") and (not raw or "permission_overwrites" in changes):
                access = True
            if o["kind"] == "thread" and not raw and o.get("starter"):
                warnings.append(f"{k}: creates a post with the supplied starter, as Rosy; mentions suppressed")
            if o["kind"] == "thread" and raw and raw.get("thread_metadata", {}).get("archived") and any(f != "archived" for f in changes):
                warnings.append(f"{k}: temporarily unarchives this thread to edit it, then restores its desired/original archive state")
                access = True
            if "permission_overwrites" in changes and o.get("type") == 4:
                warnings.append(f"{k}: category permission edits also affect its synchronized children")
            if "position" in o and (raw or {}).get("position") != o["position"]:
                access = access or o["kind"] == "role"
            # Do not put entire binary assets in reports.
            preview = {f: {"before": c["before"], "after": "<image data>" if f in {"image", "icon"} and c["after"] else c["after"]} for f,c in changes.items()}
            ops.append({"key": k, "action": "update" if raw else "create", "target": target, "status": "ready", "before": object_snapshot(raw, payload) if raw else {}, "preview": preview, "access": access})
        except Exception as exc:
            errors.append(f"{k}: {type(exc).__name__}: {exc}")
    # Reordering runs last; creation shifts positions, so position checks use live state then.
    for k in sequence:
        o = objects[k]
        new_of_kind = any(x["action"] == "create" and objects[x["key"]]["kind"] == o["kind"] for x in ops)
        if "position" in o and o["mode"] != "bind" and any(x["key"] == k for x in ops) and (new_of_kind or live_positions.get(k) != o["position"]):
            ops.append({"key": k, "action": "position", "status": "ready", "target": project.target(o), "position": o["position"], "access": True, "preview": {"position": {"before": live_positions.get(k), "after": o["position"]}}})
    plan = {"id": uuid4().hex[:12], "revision": project.state["revision"], "guild_id": project.gid, "selection": selection, "created_utc": now(), "operations": ops, "errors": errors, "warnings": warnings}
    atomic(project.plan_path(plan["id"]), plan)
    project.state["active_plan"] = plan["id"]
    project.save()
    return plan


async def apply_plan(project, api, plan_id, *, max_ops=10, allow_access=False):
    plan = load(project.plan_path(plan_id))
    if plan["guild_id"] != project.gid or plan["revision"] != project.state["revision"] or project.state["active_plan"] != plan_id:
        raise ManagerError("Plan is stale; preview the current revision")
    if plan["errors"]:
        raise ManagerError("Preview contains blockers. Fix them and preview again; nothing applied.")
    if not allow_access and any(op["access"] and op["status"] != "done" for op in plan["operations"]):
        raise ManagerError("Access, role order or object-creation changes require allow_access=true")
    count = 0
    for op in plan["operations"]:
        if op["status"] == "done":
            continue
        if count >= max_ops:
            break
        k = op["key"]
        o = project.objects[k]
        if k in project.state["pending"]:
            raise ManagerError(f"{k}: a creation may have succeeded. Inspect Discord and bind the actual ID before a new preview.")
        try:
            target = project.target(o)
            raw = await api.get(o["kind"], target) if target else None
            typecheck(o, raw)
            if target and not raw:
                raise ManagerError("Previously bound object is missing")
            if op["action"] == "position":
                if not raw:
                    raise ManagerError("Cannot order a missing object")
                if raw.get("position") != op["position"]:
                    await api.position(o["kind"], target, op["position"])
                    actual = await api.get(o["kind"], target)
                    if not actual or actual.get("position") != op["position"]:
                        raise ManagerError(f"Discord did not accept exact position {op['position']}; inspect ordering and re-preview")
            elif op["action"] == "bind":
                if not raw:
                    raise ManagerError("Binding target missing")
                project.state["bindings"][k] = target
                project.save()
            elif raw:
                # Verify against preview (or already-achieved desired state after a crash).
                payload = await payload_for(project, api, o, raw)
                changed = diff_values(raw, payload)
                # A crash during an archived-thread edit can leave it open; we own that
                # specific temporary state and will restore the requested/original state.
                if op.get("temporarily_opened") and raw.get("thread_metadata", {}).get("archived") is False:
                    payload.setdefault("archived", op["temporarily_opened"]["restore_archived"])
                    changed = diff_values(raw, payload)
                drift = [f for f in changed if f in op["before"] and visible(raw, f) != op["before"][f] and not (f == "archived" and op.get("temporarily_opened"))]
                if drift:
                    raise ManagerError(f"Live settings changed since preview: {', '.join(drift)}. Re-preview before overwriting.")
                if changed:
                    body = {f: payload[f] for f in changed}
                    if o["kind"] == "thread" and raw.get("thread_metadata", {}).get("archived") and any(f != "archived" for f in body):
                        if "archived" not in body or body["archived"] is not False:
                            op["temporarily_opened"] = {"restore_archived": payload.get("archived", True)}
                            atomic(project.plan_path(plan_id), plan)
                            await api.write(o, target, {"archived": False})
                            body["archived"] = op["temporarily_opened"]["restore_archived"]
                    try:
                        await api.write(o, target, body)
                    except Exception:
                        if op.get("temporarily_opened"):
                            try:
                                await api.write(o, target, {"archived": op["temporarily_opened"]["restore_archived"]})
                            except Exception:
                                LOG.exception("Could not restore thread archive state")
                        raise
                    op.pop("temporarily_opened", None)
                project.state["bindings"][k] = target
                project.state["applied"][k] = {"utc": now(), "settings_hash": digest(o["settings"]), "target": target}
                project.save()
            else:
                if op["action"] != "create":
                    raise ManagerError("Expected existing object; refusing creation")
                payload = await payload_for(project, api, o, None)
                parent = None
                # Thread creation has separate archive/lock phase; persist ID before applying those fields.
                finish = {}
                if o["kind"] == "thread":
                    parent = await resolve(o["parent"], project, api)
                    p = await api.get("channel", parent)
                    if not p:
                        raise ManagerError("Missing thread parent")
                    finish = {f: payload.pop(f) for f in ("archived", "locked") if f in payload}
                    if p["type"] in FORUM_TYPES:
                        starter = await resolve(o.get("starter", {}), project, api)
                        if set(starter) - {"content", "embeds"} or not (starter.get("content") or starter.get("embeds")):
                            raise ManagerError("Forum starter must explicitly contain content or embeds")
                        payload["message"] = {**starter, "allowed_mentions": {"parse": []}}
                        payload.pop("invitable", None)
                    else:
                        if o["type"] == 10:
                            raise ManagerError("Announcement threads must originate from a message; automatic recreation unsupported")
                        payload["type"] = o["type"]
                        payload.pop("applied_tags", None)
                        if o["type"] != 12:
                            payload.pop("invitable", None)
                project.state["pending"][k] = {"utc": now(), "plan": plan_id, "kind": o["kind"], "name": payload.get("name")}
                project.save()
                # Never automatically retry a possibly successful POST.
                try:
                    created = await api.write(o, None, payload, parent)
                except Exception as exc:
                    if getattr(exc, "status", None) in {400, 401, 403, 404, 405, 413, 415, 422, 429}:
                        project.state["pending"].pop(k, None)
                        project.save()
                    raise
                target = sid(created["id"])
                project.state["bindings"][k] = target
                project.state["pending"].pop(k, None)
                project.state["applied"][k] = {"utc": now(), "target": target, "settings_hash": digest(o["settings"])}
                project.save()
                if finish:
                    await api.write(o, target, finish)
            op.update(status="done", target=target, completed_utc=now())
            op.pop("error", None)
            project.log({"key": k, "action": op["action"], "target": target, "result": "done", "plan": plan_id})
            count += 1
        except Exception as exc:
            op.update(status="failed", error=f"{type(exc).__name__}: {exc}"[:2000])
            project.log({"key": k, "action": op["action"], "error": op["error"], "plan": plan_id})
            atomic(project.plan_path(plan_id), plan)
            break
        atomic(project.plan_path(plan_id), plan)
    return plan


TYPE_NAMES = {0: "text", 2: "voice", 4: "category", 5: "announcement", 10: "announcement_thread",
              11: "public_thread", 12: "private_thread", 13: "stage", 15: "forum", 16: "media"}


def _excerpt(text, limit=300):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def build_content_index(gid, guild, channels, threads, starters=None, message_counts=None):
    """Readable map of the export: categories > channels (with descriptions and
    forum settings) > threads/forum posts (with tags, state and starter text)."""
    starters = starters or {}
    message_counts = message_counts or {}
    url = lambda cid: f"https://discord.com/channels/{gid}/{cid}"
    by_id = {str(c["id"]): c for c in channels}
    kids = {}
    for t in threads:
        kids.setdefault(str(t.get("parent_id")), []).append(t)

    def thread_entry(t, parent):
        meta = t.get("thread_metadata") or {}
        tag_names = {str(x.get("id")): x.get("name") for x in (parent or {}).get("available_tags") or []}
        kind = "forum_post" if (parent or {}).get("type") in FORUM_TYPES else TYPE_NAMES.get(t.get("type"), str(t.get("type")))
        entry = {"id": str(t["id"]), "name": t.get("name"), "type": kind, "url": url(t["id"]),
                 "owner_id": str(t.get("owner_id") or ""), "created": meta.get("create_timestamp"),
                 "archived": meta.get("archived"), "locked": meta.get("locked"),
                 "invitable": meta.get("invitable") if t.get("type") == 12 else None,
                 "message_count": t.get("message_count"), "member_count": t.get("member_count"),
                 "applied_tags": [tag_names.get(str(x), str(x)) for x in t.get("applied_tags") or []],
                 "messages_saved": message_counts.get(str(t["id"]), 0)}
        st = starters.get(str(t["id"]))
        if st:
            entry["starter"] = {"author_id": str((st.get("author") or {}).get("id", "")),
                                "content": st.get("content", ""),
                                "embeds": len(st.get("embeds") or []), "attachments": len(st.get("attachments") or [])}
        return entry

    def channel_entry(c):
        e = {"id": str(c["id"]), "name": c.get("name"), "type": TYPE_NAMES.get(c.get("type"), str(c.get("type"))),
             "url": url(c["id"]), "description": c.get("topic") or "", "nsfw": bool(c.get("nsfw")),
             "slowmode_seconds": c.get("rate_limit_per_user") or 0, "position": c.get("position"),
             "messages_saved": message_counts.get(str(c["id"]), 0)}
        if c.get("type") in FORUM_TYPES:
            e["forum"] = {"guidelines": c.get("topic") or "",
                          "tags": [{"id": str(x.get("id")), "name": x.get("name"), "moderated": x.get("moderated"),
                                    "emoji": x.get("emoji_name") or x.get("emoji_id")} for x in c.get("available_tags") or []],
                          "require_tag": bool(int(c.get("flags") or 0) & (1 << 4)),
                          "default_reaction": c.get("default_reaction_emoji"),
                          "default_sort_order": c.get("default_sort_order"),
                          "default_layout": c.get("default_forum_layout"),
                          "default_post_slowmode": c.get("default_thread_rate_limit_per_user"),
                          "default_auto_archive_minutes": c.get("default_auto_archive_duration")}
        posts = sorted(kids.get(str(c["id"]), []), key=lambda t: int(t["id"]))
        e["threads"] = [thread_entry(t, c) for t in posts]
        return e

    cats = sorted((c for c in channels if c.get("type") == 4), key=lambda c: (c.get("position", 0), int(c["id"])))
    order = lambda c: (1 if c.get("type") in (2, 13) else 0, c.get("position", 0), int(c["id"]))
    out_cats = []
    for cat in cats:
        members = sorted((c for c in channels if str(c.get("parent_id")) == str(cat["id"]) and c.get("type") != 4), key=order)
        out_cats.append({"id": str(cat["id"]), "name": cat.get("name"), "channels": [channel_entry(c) for c in members]})
    cat_ids = {str(c["id"]) for c in cats}
    loose = sorted((c for c in channels if c.get("type") != 4 and str(c.get("parent_id")) not in cat_ids), key=order)
    orphans = [t for t in threads if str(t.get("parent_id")) not in by_id]
    all_threads = [t for t in threads]
    return {"format": "rosy-content-index-v1", "guild": {"id": str(gid), "name": (guild or {}).get("name"),
                                                         "description": (guild or {}).get("description")},
            "counts": {"categories": len(cats), "channels": sum(1 for c in channels if c.get("type") != 4),
                       "forums": sum(1 for c in channels if c.get("type") in FORUM_TYPES),
                       "threads": len(all_threads),
                       "forum_posts": sum(1 for t in all_threads if (by_id.get(str(t.get("parent_id"))) or {}).get("type") in FORUM_TYPES),
                       "private_threads": sum(1 for t in all_threads if t.get("type") == 12),
                       "archived_threads": sum(1 for t in all_threads if (t.get("thread_metadata") or {}).get("archived")),
                       "messages_saved": sum(message_counts.values())},
            "categories": out_cats, "uncategorized": [channel_entry(c) for c in loose],
            "threads_with_unknown_parent": [thread_entry(t, None) for t in orphans]}


def content_index_markdown(index):
    lines = [f"# {index['guild'].get('name') or 'Server'} content index", ""]
    if index["guild"].get("description"):
        lines += [index["guild"]["description"], ""]
    c = index["counts"]
    lines += [f"{c['channels']} channels in {c['categories']} categories, {c['forums']} forums, {c['threads']} threads "
              f"({c['forum_posts']} forum posts, {c['private_threads']} private, {c['archived_threads']} archived), "
              f"{c['messages_saved']} messages saved.", ""]

    def channel(ch):
        out = [f"### #{ch['name']} ({ch['type']}) {ch['url']}"]
        if ch.get("description"):
            out += ["", ch["description"]]
        if ch.get("forum"):
            tags = ", ".join(t["name"] for t in ch["forum"]["tags"]) or "none"
            out += ["", f"Tags: {tags}" + (" (a tag is required)" if ch["forum"]["require_tag"] else "")]
        if ch["threads"]:
            out += ["", f"Threads/posts ({len(ch['threads'])}):"]
            for t in ch["threads"]:
                flags = [t["type"]] + (["archived"] if t.get("archived") else []) + (["locked"] if t.get("locked") else [])
                tags = f" [{', '.join(t['applied_tags'])}]" if t.get("applied_tags") else ""
                out.append(f"- {t['name']}{tags} ({', '.join(flags)}) {t['url']}")
                if t.get("starter", {}).get("content"):
                    out.append(f"  > {_excerpt(t['starter']['content'], 200)}")
        return out + [""]

    for cat in index["categories"]:
        lines += [f"## {cat['name']}", ""]
        for ch in cat["channels"]:
            lines += channel(ch)
    if index["uncategorized"]:
        lines += ["## (no category)", ""]
        for ch in index["uncategorized"]:
            lines += channel(ch)
    return "\n".join(lines) + "\n"


class ExportJob:
    """Durable page-by-page archive. A repeated GET is safe after interruption."""
    def __init__(self, root, gid, job_id):
        self.gid = sid(gid)
        self.id = path_key(job_id, "export ID")
        self.path = Path(root) / self.gid / "exports" / self.id
        self.state_path = self.path / "status.json"
        self.state = load(self.state_path) if self.state_path.exists() else None

    def save(self):
        atomic(self.state_path, self.state)

    def start(self, scope, threads, private, messages, images, portable_starters=False):
        if self.state is not None:
            raise ManagerError("Export already exists")
        self.state = {"id": self.id, "guild_id": self.gid, "status": "queued", "scope": scope or None,
                      "threads": threads, "include_private": private, "message_limit": messages, "images": images, "portable_starters": portable_starters,
                      "created_utc": now(), "queue": [], "warnings": [], "pages": 0, "phase": "inventory"}
        self.save()

    def save_raw(self, rel, value):
        atomic(self.path / "archive" / rel, value)

    def read_raw(self, rel):
        return load(self.path / "archive" / rel)

    async def inventory(self, api):
        g, roles, channels, emojis = await api.inventory()
        self.save_raw("guild.json", g)
        self.save_raw("roles.json", roles)
        self.save_raw("channels.json", channels)
        self.save_raw("emojis.json", emojis)
        by_id = {str(c["id"]): c for c in channels}
        scope = self.state["scope"]
        if scope:
            if scope not in by_id:
                raw = await api.get("thread", scope)
                if not raw or raw.get("type") not in THREAD_TYPES:
                    raise ManagerError("Scope is not a supported guild channel/thread")
                if raw.get("type") == 12 and not self.state["include_private"]:
                    raise ManagerError("Private thread scope requires include_private=true")
                self.save_raw(f"threads/{scope}.json", raw)
                parents = set()
                self.state["direct_thread"] = scope
            else:
                parents = {scope}
                if by_id[scope].get("type") == 4:
                    parents |= {i for i, c in by_id.items() if str(c.get("parent_id")) == scope}
        else:
            parents = set(by_id)
        self.state["parents"] = sorted(parents)
        queue = []
        if self.state["threads"] and not self.state.get("direct_thread"):
            queue.append({"kind": "active"})
            for i in sorted(parents):
                typ = by_id[i]["type"]
                if typ in {0, 5, 15, 16}:
                    queue.append({"kind": "archived", "channel": i, "private": False, "before": None, "page": 0})
                if typ == 0 and self.state["include_private"]:
                    queue.append({"kind": "archived", "channel": i, "private": True, "before": None, "page": 0})
        if self.state["images"] and not scope:
            queue += [{"kind": "emoji", "emoji": e} for e in emojis if not e.get("managed")]
        self.state.update(queue=queue, phase="collect")
        self.save()

    def retain_thread(self, raw):
        if raw.get("type") == 12 and not self.state["include_private"]:
            return
        if str(raw.get("parent_id")) not in self.state["parents"] and str(raw["id"]) != self.state.get("direct_thread"):
            return
        i = sid(raw["id"])
        self.save_raw(f"threads/{i}.json", raw)

    async def step(self, api, q):
        kind = q["kind"]
        if kind == "active":
            data = await api.call("GET", "/guilds/{guild_id}/threads/active")
            for t in data.get("threads", []):
                self.retain_thread(t)
            return True
        if kind == "archived":
            p = {"limit": 100}
            if q["before"]:
                p["before"] = q["before"]
            route = "/channels/{channel_id}/threads/archived/" + ("private" if q["private"] else "public")
            data = await api.call("GET", route, channel_id=q["channel"], params=p)
            ts = data.get("threads", [])
            for t in ts:
                self.retain_thread(t)
            if not data.get("has_more"):
                return True
            cursor = ts[-1].get("thread_metadata", {}).get("archive_timestamp") if ts else None
            if not cursor or cursor == q["before"]:
                raise ManagerError("Archive pagination cursor did not advance")
            q.update(before=cursor, page=q["page"] + 1)
            return False
        if kind == "emoji":
            e = q["emoji"]
            data = await api.image(e)
            self.save_raw(f"emoji_assets/{sid(e['id'])}.json", data)
            return True
        if kind == "starter":
            data = await api.call("GET", "/channels/{channel_id}/messages/{message_id}", channel_id=q["channel"], message_id=q["channel"])
            self.save_raw(f"starters/{q['channel']}.json", data)
            return True
        if kind == "messages":
            remaining = self.state["message_limit"] - q["count"] if self.state["message_limit"] >= 0 else 100
            if remaining <= 0:
                return True
            p = {"limit": min(100, remaining)}
            if q["before"]:
                p["before"] = q["before"]
            data = await api.call("GET", "/channels/{channel_id}/messages", channel_id=q["channel"], params=p)
            if not data:
                return True
            self.save_raw(f"messages/{q['channel']}/{q['page']:09d}.json", data)
            cursor = sid(data[-1]["id"])
            if cursor == q["before"]:
                raise ManagerError("Message pagination cursor did not advance")
            q.update(before=cursor, count=q["count"] + len(data), page=q["page"] + 1)
            return len(data) < p["limit"] or (self.state["message_limit"] >= 0 and q["count"] >= self.state["message_limit"])
        raise ManagerError("Unknown export step")

    def content_index(self):
        archive = self.path / "archive"
        starters = {}
        for p in (archive / "starters").glob("*.json"):
            starters[p.stem] = load(p)
        counts = {}
        for folder in (archive / "messages").glob("*"):
            pages = sorted(folder.glob("*.json"))
            counts[folder.name] = sum(len(load(p)) for p in pages)
            if pages and folder.name not in starters:
                # Forum post starters are the oldest message in the thread (same ID as the thread).
                for m in load(pages[-1]):
                    if str(m.get("id")) == folder.name:
                        starters[folder.name] = m
        channels = self.read_raw("channels.json")
        if self.state.get("scope"):
            keep = set(self.state.get("parents") or [])
            keep |= {str(c.get("parent_id")) for c in channels if str(c["id"]) in keep}
            channels = [c for c in channels if str(c["id"]) in keep]
        return build_content_index(self.gid, self.read_raw("guild.json"), channels,
                                   self.collect_threads(), starters, counts)

    def collect_threads(self):
        return [load(p) for p in sorted((self.path / "archive" / "threads").glob("*.json"))]

    def queue_messages(self):
        starter_steps = []
        if self.state.get("portable_starters"):
            forums = {str(c["id"]) for c in self.read_raw("channels.json") if c["type"] in FORUM_TYPES}
            starter_steps = [{"kind": "starter", "channel": str(t["id"])} for t in self.collect_threads() if str(t.get("parent_id")) in forums]
        if not self.state["message_limit"]:
            return starter_steps
        ids = {str(t["id"]) for t in self.collect_threads()}
        ids |= {str(c["id"]) for c in self.read_raw("channels.json") if c["type"] in {0, 2, 5, 13} and str(c["id"]) in self.state["parents"]}
        return starter_steps + [{"kind": "messages", "channel": i, "before": None, "count": 0, "page": 0} for i in sorted(ids)]

    def package(self):
        images = {p.stem: load(p) for p in (self.path / "archive" / "emoji_assets").glob("*.json")}
        doc = convert_snapshot(self.gid, self.read_raw("guild.json"), self.read_raw("roles.json"), self.read_raw("channels.json"),
                               self.read_raw("emojis.json"), self.collect_threads(), self.state["scope"], images,
                               include_private=self.state["include_private"])
        if self.state.get("portable_starters"):
            for o in doc["objects"]:
                if o["kind"] != "thread":
                    continue
                p = self.path / "archive" / "starters" / (o["source_id"] + ".json")
                if p.exists():
                    m = load(p)
                    starter = {}
                    if m.get("content"):
                        starter["content"] = m["content"]
                    # Only portable embed fields; server-generated providers, proxy URLs and sizes are read-only.
                    embeds = []
                    for raw in m.get("embeds", []):
                        if raw.get("type", "rich") != "rich":
                            continue
                        e = pick(raw, {"title", "description", "url", "timestamp", "color", "fields"})
                        for part, allowed in (("footer", {"text", "icon_url"}), ("author", {"name", "url", "icon_url"}), ("image", {"url"}), ("thumbnail", {"url"})):
                            if raw.get(part):
                                e[part] = pick(raw[part], allowed)
                        if e:
                            embeds.append(e)
                    if embeds:
                        starter["embeds"] = embeds[:10]
                    if starter:
                        o["starter"] = starter
                    else:
                        self.state["warnings"].append({"step": {"kind": "starter", "channel": o["source_id"]}, "error": "Starter has no portable text or rich embeds; supply starter manually before recreating"})
                    if m.get("attachments"):
                        self.state["warnings"].append({"step": {"kind": "starter", "channel": o["source_id"]}, "error": "Starter attachments archived as metadata only; not reuploaded"})
        doc["export_report"] = {"warnings": self.state["warnings"], "private_threads_included": self.state["include_private"],
                                "message_history": self.state["message_limit"], "portable_starters": self.state.get("portable_starters", False), "history_import": "archive only (explicit starter text/embeds can create a forum post)", "source_snapshot": self.state["created_utc"]}
        validate(doc)
        atomic(self.path / "template.json", doc)
        target = self.path / ("server-export-" + self.id + ".zip")
        tmp = target.with_suffix(".tmp")
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=4, allowZip64=True) as z:
            z.write(self.path / "template.json", "template.json")
            for p in sorted((self.path / "archive").rglob("*.json")):
                rel = p.relative_to(self.path).as_posix()
                if self.state["scope"] and rel in {"archive/channels.json", "archive/guild.json", "archive/roles.json", "archive/emojis.json"}:
                    # The inventory is necessary for resolving dependencies, but the partial
                    # downloadable package should not include unrelated raw server settings.
                    continue
                z.write(p, rel)
            z.writestr("export-report.json", json.dumps(doc["export_report"], indent=2))
            try:
                index = self.content_index()
                z.writestr("content-index.json", json.dumps(index, indent=2, ensure_ascii=False))
                z.writestr("content-index.md", content_index_markdown(index))
            except Exception as exc:  # the raw archive is still complete
                LOG.exception("Content index failed")
                z.writestr("content-index-error.txt", f"{type(exc).__name__}: {exc}")
        os.replace(tmp, target)
        return target

    async def run(self, api, pages=100, pause=lambda: False):
        if not self.state:
            raise ManagerError("Unknown export")
        if self.state["status"] == "complete":
            return self.path / ("server-export-" + self.id + ".zip")
        self.state["status"] = "running"
        self.state.pop("error", None)
        self.save()
        try:
            if self.state["phase"] == "inventory":
                await self.inventory(api)
            for _ in range(pages):
                if pause():
                    break
                if not self.state["queue"]:
                    if self.state["phase"] == "collect":
                        self.state.update(phase="history", queue=self.queue_messages())
                        self.save()
                        continue
                    target = await asyncio.to_thread(self.package)
                    self.state.update(status="complete", completed_utc=now(), package=str(target))
                    self.save()
                    return target
                q = self.state["queue"][0]
                try:
                    done = await self.step(api, q)
                except Exception as e:
                    # A restricted endpoint is explicitly reported, not treated as complete data.
                    if getattr(e, "status", None) in {403, 404} or q["kind"] == "emoji":
                        self.state["warnings"].append({"step": q.copy(), "error": str(e)[:1000]})
                        done = True
                    else:
                        raise
                if done:
                    self.state["queue"].pop(0)
                self.state["pages"] += 1
                self.save()
            self.state["status"] = "paused"
            self.save()
        except Exception as e:
            self.state.update(status="failed", error=f"{type(e).__name__}: {e}"[:2000])
            self.save()
            raise
        return None


# Discord command integration. The existing publisher's registration and state remain separate.
def register_server_manager(client, guild_id, publisher):
    import discord
    from discord import app_commands
    # app_commands resolves annotations through the module globals.
    globals()["discord"] = discord
    globals()["app_commands"] = app_commands
    gid = sid(guild_id)
    tree = client.tree
    scope = discord.Object(id=int(gid))
    lock = asyncio.Lock()
    tasks = {}
    paused = set()
    root = ROOT

    def project(name):
        return Project(root, gid, name)

    def api():
        return Backend(client, gid)

    async def guard(i):
        if str(i.guild_id) != gid or not isinstance(i.user, discord.Member) or not i.user.guild_permissions.administrator:
            await i.response.send_message("Configured server administrators only.", ephemeral=True)
            return False
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            await api().authorize(i.user.id)
        except Exception as exc:
            await i.edit_original_response(content=f"Authorization failed: {str(exc)[:1500]}")
            return False
        return True

    async def report(i, text, path=None):
        text = text[:1700]
        if path:
            path = Path(path)
            try:
                await i.edit_original_response(content=text, attachments=[discord.File(path, filename=path.name)])
                return
            except discord.HTTPException:
                text += f"\nSaved on the bot computer: `{path}`"
        await i.edit_original_response(content=text[:1990])

    async def fail(i, exc):
        LOG.exception("Server manager operation failed")
        await report(i, f"{type(exc).__name__}: {exc}")

    def command(name, description):
        def decorate(fn):
            fn = app_commands.guild_only()(fn)
            fn = app_commands.default_permissions(administrator=True)(fn)
            return tree.command(name=name, description=description, guild=scope)(fn)
        return decorate

    def ensure_idle():
        if publisher.resetting or publisher.lock.locked() or publisher.channels_lock.locked() or (publisher.task and not publisher.task.done()):
            raise ManagerError("Pause the publisher/channel operations before applying server changes")

    @command("server_stage", "Stage a JSON/ZIP template revision; existing references and progress survive.")
    async def server_stage(i: discord.Interaction, project_name: str, file: discord.Attachment, replace: bool = False):
        if not await guard(i):
            return
        try:
            if file.size > MAX_UPLOAD:
                raise ManagerError("Upload exceeds 64 MiB. Use /server_stage_local for large exports.")
            data = await file.read()
            doc = await asyncio.to_thread(read_upload, data, file.filename)
            async with lock:
                p = project(project_name)
                revision = p.stage(doc, replace)
            await report(i, f"Staged `{p.name}` revision {revision}: {len(p.objects)} objects. No server objects changed. Run /server_preview.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_stage_local", "Stage a completed export saved on Rosy's computer.")
    async def server_stage_local(i: discord.Interaction, project_name: str, export_id: str, replace: bool = False):
        if not await guard(i):
            return
        try:
            e = ExportJob(root, gid, export_id)
            if not e.state or e.state["status"] != "complete":
                raise ManagerError("Export is not complete")
            async with lock:
                p = project(project_name)
                revision = p.stage(load(e.path / "template.json"), replace)
            await report(i, f"Staged `{p.name}` revision {revision} with {len(p.objects)} objects. No live changes.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_stage_disk", "Stage a JSON or ZIP from the bot computer's server-manager imports folder.")
    async def server_stage_disk(i: discord.Interaction, project_name: str, filename: str, replace: bool = False):
        if not await guard(i):
            return
        try:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\.(?:json|zip)", filename, re.I):
                raise ManagerError("Use a simple .json or .zip filename, not a path")
            directory = root / gid / "imports"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / filename
            if path.is_symlink() or not path.is_file() or path.resolve().parent != directory.resolve():
                raise ManagerError(f"Place the file in {directory}")
            def read_disk():
                if path.suffix.lower() == ".zip":
                    with zipfile.ZipFile(path) as z:
                        entries = [x for x in z.infolist() if x.filename == "template.json"]
                        if len(entries) != 1 or entries[0].file_size > MAX_TEMPLATE:
                            raise ManagerError("ZIP must contain one root template.json below 128 MiB")
                        with z.open(entries[0]) as f:
                            raw = f.read(MAX_TEMPLATE + 1)
                else:
                    with path.open("rb") as f:
                        raw = f.read(MAX_TEMPLATE + 1)
                if len(raw) > MAX_TEMPLATE:
                    raise ManagerError("Template exceeds 128 MiB")
                return json.loads(raw.decode("utf-8-sig"))
            doc = await asyncio.to_thread(read_disk)
            async with lock:
                p = project(project_name)
                revision = p.stage(doc, replace)
            await report(i, f"Staged `{p.name}` revision {revision}: {len(p.objects)} objects; no live changes.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_preview", "Diff a staged project against the live server; select a module or object key.")
    async def server_preview(i: discord.Interaction, project_name: str, selection: str = ""):
        if not await guard(i):
            return
        try:
            async with lock:
                p = project(project_name)
                plan = await make_plan(p, api(), selection)
            changes = sum(bool(o.get("preview")) for o in plan["operations"])
            await report(i, f"Plan `{plan['id']}` for `{p.name}` r{plan['revision']}: {len(plan['operations'])} operations, {changes} with changes/order, {len(plan['errors'])} blockers. No live changes. Review the JSON before /server_apply.", p.plan_path(plan["id"]))
        except Exception as exc:
            await fail(i, exc)

    @command("server_apply", "Apply or resume a reviewed plan in a small batch; no permanent deletions.")
    async def server_apply(i: discord.Interaction, project_name: str, plan_id: str, confirm: str,
                           max_ops: app_commands.Range[int, 1, 50] = 10, allow_access: bool = False):
        if not await guard(i):
            return
        try:
            if confirm != "APPLY":
                raise ManagerError("Set confirm to APPLY after reviewing the plan")
            async with lock:
                ensure_idle()
                async with publisher.channels_lock:
                    p = project(project_name)
                    plan = await apply_plan(p, api(), plan_id, max_ops=max_ops, allow_access=allow_access)
            done = sum(o["status"] == "done" for o in plan["operations"])
            failed = [o for o in plan["operations"] if o["status"] == "failed"]
            status = f"Completed {done}/{len(plan['operations'])}."
            if failed:
                status += f" Stopped at `{failed[-1]['key']}`: {failed[-1].get('error', '')[:700]}"
            elif done < len(plan["operations"]):
                status += " Repeat /server_apply with the same plan ID to continue."
            await report(i, status, p.plan_path(plan_id))
        except Exception as exc:
            await fail(i, exc)

    @command("server_bind", "Adopt an existing object or resolve an uncertain creation without recreating it.")
    async def server_bind(i: discord.Interaction, project_name: str, object_key: str, target_id: str, confirm: str):
        if not await guard(i):
            return
        try:
            if confirm != "BIND":
                raise ManagerError("Set confirm to BIND after verifying the actual target")
            async with lock:
                p = project(project_name)
                o = p.objects.get(object_key)
                if not o:
                    raise ManagerError("Unknown object key")
                t = sid(target_id)
                raw = await api().get(o["kind"], t)
                if not raw:
                    raise ManagerError("Target not found in this guild")
                typecheck(o, raw)
                if any(k != object_key and q["kind"] == o["kind"] and p.target(q) == t for k,q in p.objects.items()):
                    raise ManagerError("Another key is bound to this object")
                if o.get("target_id") and o["target_id"] != t:
                    raise ManagerError("Revise explicit target_id before rebinding")
                p.state["bindings"][object_key] = t
                p.state["pending"].pop(object_key, None)
                p.state["active_plan"] = None
                p.save()
                p.log({"key": object_key, "action": "bind", "target": t})
            await report(i, f"Bound `{object_key}` to `{t}`. Re-preview the project.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_retry_create", "Clear an uncertain creation after verifying no duplicate exists.")
    async def server_retry_create(i: discord.Interaction, project_name: str, object_key: str, confirm: str):
        if not await guard(i):
            return
        try:
            if confirm != "VERIFIED ABSENT":
                raise ManagerError("Inspect Discord first. Set confirm to VERIFIED ABSENT only if no object was created.")
            async with lock:
                p = project(project_name)
                if object_key not in p.state["pending"]:
                    raise ManagerError("No uncertain creation for this key")
                p.state["pending"].pop(object_key)
                p.state["active_plan"] = None
                p.save()
                p.log({"key": object_key, "action": "clear uncertain creation"})
            await report(i, "Pending marker cleared. Preview again; no object has been created.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_recreate_missing", "Prepare a missing object for recreation while retaining its reference key.")
    async def server_recreate_missing(i: discord.Interaction, project_name: str, object_key: str, confirm: str):
        if not await guard(i):
            return
        try:
            if confirm != "RECREATE MISSING":
                raise ManagerError("Set confirm to RECREATE MISSING after inspecting the original object")
            async with lock:
                p = project(project_name)
                o = p.objects.get(object_key)
                if not o or o["kind"] == "guild" or o.get("everyone") or o["mode"] == "bind":
                    raise ManagerError("This object is not eligible for automatic recreation")
                if object_key in p.state["pending"]:
                    raise ManagerError("Resolve the uncertain creation first")
                target = p.target(o)
                if not target or await api().get(o["kind"], target) is not None:
                    raise ManagerError("Object is not confirmed missing; no duplicate will be created")
                rows = copy.deepcopy(p.objects)
                row = rows[object_key]
                row.pop("target_id", None)
                row.pop("source_id", None)
                row["mode"] = "create"
                p.stage(template(rows.values()), replace=True)
                p.state["bindings"].pop(object_key, None)
                p.state["applied"].pop(object_key, None)
                p.save()
                p.log({"key": object_key, "action": "prepare recreation", "old_target": target})
            await report(i, f"Prepared `{object_key}` for recreation with the same reference key. Re-preview; no Discord object has changed.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_project", "Download current staged JSON, bindings and progress for a project.")
    async def server_project(i: discord.Interaction, project_name: str):
        if not await guard(i):
            return
        try:
            async with lock:
                p = project(project_name)
                if not p.state["revision"]:
                    raise ManagerError("Unknown project")
                path = p.path / "project-export.json"
                rows = copy.deepcopy(list(p.objects.values()))
                for o in rows:
                    bound = p.state["bindings"].get(o["key"])
                    if bound:
                        o["source_id"] = bound
                        o["source_guild_id"] = gid
                        o.pop("target_id", None)
                        if o["mode"] == "create":
                            o["mode"] = "upsert"
                atomic(path, template(rows, target_guild_id=gid, revision=p.state["revision"], progress=p.state))
            await report(i, f"Project `{p.name}` r{p.state['revision']}; {len(p.state['bindings'])} bound objects, {len(p.state['pending'])} uncertain creations.", path)
        except Exception as exc:
            await fail(i, exc)

    def launch(e, pages, requester, notify=None):
        if e.id in tasks and not tasks[e.id].done():
            raise ManagerError("Export already running")
        paused.discard(e.id)
        async def runner():
            try:
                b = api()
                await b.authorize(requester)
                await e.run(b, pages, pause=lambda: e.id in paused)
            except Exception as exc:
                LOG.exception("Export %s failed", e.id)
                if e.state:
                    e.state.update(status="failed", error=str(exc)[:2000])
                    e.save()
            if notify is not None:
                try:
                    await notify(e)
                except Exception:
                    LOG.exception("Export %s finished but the notice could not be sent", e.id)
        tasks[e.id] = asyncio.create_task(runner(), name="rosy-export-" + e.id)

    @command("server_export", "Export server or channel/category/thread metadata, with optional paginated history.")
    async def server_export(i: discord.Interaction, channel_id: str = "", threads: bool = True,
                            include_private: bool = False, message_limit: app_commands.Range[int, -1, 1000000] = 0,
                            emoji_images: bool = True, pages: app_commands.Range[int, 1, 10000] = 200, portable_starters: bool = False):
        if not await guard(i):
            return
        try:
            if channel_id:
                channel_id = sid(channel_id)
            if (message_limit or portable_starters) and not client.intents.message_content:
                raise ManagerError("Message history requires Message Content intent enabled in code and Developer Portal")
            e = ExportJob(root, gid, uuid4().hex[:12])
            e.start(channel_id, threads, include_private, message_limit, emoji_images, portable_starters)
            launch(e, pages, i.user.id)
            await report(i, f"Export `{e.id}` started on Rosy's computer. /server_export_status export_id:{e.id} retrieves progress/package. Limit {pages} pages per run; resume with /server_export_resume.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_export_everything", "Export ALL server data: channels, descriptions, forums, every thread incl. private, and messages.")
    @app_commands.describe(message_limit="Messages per channel/thread: -1 = all (default), 0 = none",
                           include_private="Include private threads (default yes)")
    async def server_export_everything(i: discord.Interaction, message_limit: app_commands.Range[int, -1, 1000000] = -1,
                                       include_private: bool = True):
        if not await guard(i):
            return
        try:
            e = ExportJob(root, gid, uuid4().hex[:12])
            e.start("", True, include_private, message_limit, True, True)
            requester = i.user
            followup = i.followup

            async def notify(job):
                s = job.state or {}
                if s.get("status") == "complete":
                    text = (f"Server export `{job.id}` is complete ({s.get('pages', 0)} pages, {len(s.get('warnings', []))} warnings). "
                            f"Run `/server_export_status export_id:{job.id}` to download it. The ZIP has content-index.md "
                            "(channels, descriptions, forum posts and threads) plus the raw JSON.")
                elif s.get("status") == "paused":
                    text = f"Server export `{job.id}` paused. Run `/server_export_resume export_id:{job.id}` to continue."
                else:
                    text = f"Server export `{job.id}` stopped: {str(s.get('error', 'unknown error'))[:900]}. `/server_export_resume export_id:{job.id}` retries from the last saved page."
                try:
                    await followup.send(text, ephemeral=True)
                except discord.HTTPException:
                    await requester.send(text)

            launch(e, 1000000, i.user.id, notify=notify)
            text = (f"Full export `{e.id}` started on the VPS: every channel and category with descriptions, forum settings and tags, "
                    "all active and archived threads" + (" (private threads too)" if include_private else "") +
                    ", forum post starters, and " + ("all messages" if message_limit < 0 else f"up to {message_limit} messages per channel/thread" if message_limit else "no message history") +
                    ". You'll get a private note here (or a DM if this expires) when it finishes. "
                    f"Check anytime with `/server_export_status export_id:{e.id}`.")
            if not client.intents.message_content and message_limit:
                text += ("\n**Note:** Message Content intent is off, so other people's message text will be blank "
                         "(Rosy's own posts are still saved in full). Turn it on to get everything; see SERVER-EXPORT.md.")
            await report(i, text)
        except Exception as exc:
            await fail(i, exc)

    @command("server_export_resume", "Continue a paused, interrupted or failed export from its last saved page.")
    async def server_export_resume(i: discord.Interaction, export_id: str, pages: app_commands.Range[int, 1, 10000] = 200):
        if not await guard(i):
            return
        try:
            e = ExportJob(root, gid, export_id)
            if not e.state:
                raise ManagerError("Unknown export")
            if e.state["status"] == "complete":
                await report(i, "Export already complete.", e.state["package"])
                return
            launch(e, pages, i.user.id)
            await report(i, f"Resuming export `{e.id}` from its saved page.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_export_pause", "Pause an export after its current API page is saved.")
    async def server_export_pause(i: discord.Interaction, export_id: str):
        if not await guard(i):
            return
        try:
            e = ExportJob(root, gid, export_id)
            if not e.state:
                raise ManagerError("Unknown export")
            paused.add(e.id)
            await report(i, f"Pause requested for `{e.id}`. Its current page will be saved before stopping.")
        except Exception as exc:
            await fail(i, exc)

    @command("server_export_status", "Check an export and retrieve its completed JSON template or archive ZIP.")
    async def server_export_status(i: discord.Interaction, export_id: str, json_only: bool = False):
        if not await guard(i):
            return
        try:
            e = ExportJob(root, gid, export_id)
            if not e.state:
                raise ManagerError("Unknown export")
            s = e.state
            status = s["status"]
            if status == "running" and (e.id not in tasks or tasks[e.id].done()):
                status = "interrupted; resume available"
            text = f"Export `{e.id}`: {status}. Phase {s['phase']}; {s['pages']} pages; {len(s['queue'])} pending collections; {len(s['warnings'])} warnings."
            if s.get("error"):
                text += "\n" + s["error"][:700]
            path = (e.path / "template.json" if json_only else Path(s["package"])) if s["status"] == "complete" else e.state_path
            await report(i, text, path)
        except Exception as exc:
            await fail(i, exc)

    return {"root": root, "tasks": tasks}
