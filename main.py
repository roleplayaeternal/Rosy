"""Discord guild configuration exporter and conservative incremental JSON importer.

Requires discord.py >= 2.6 and python-dotenv. See README-discord-config.md.
No message bodies, private DMs, or credentials are exported.
"""
from __future__ import annotations

import asyncio
import copy
import csv
import hashlib
import json
import logging
import os
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import discord
from discord import app_commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()
GUILD_ID_RAW = os.getenv("DISCORD_GUILD_ID", "").strip()
EXPORT_ROOT = Path(os.getenv("EXPORT_DIRECTORY", "exports")).resolve()
EDIT_DELAY_SECONDS = max(0.0, float(os.getenv("IMPORT_EDIT_DELAY_SECONDS", "1.5")))
MAX_IMPORT_BYTES = int(os.getenv("MAX_IMPORT_BYTES", str(12 * 1024 * 1024)))
SCHEMA_VERSION = 1
AUDIT_REASON = "Guild configuration JSON incremental import"

if not TOKEN:
    raise RuntimeError("DISCORD_BOT_TOKEN is missing from .env")
try:
    GUILD_ID = int(GUILD_ID_RAW)
    if GUILD_ID <= 0:
        raise ValueError("Guild ID must be positive")
except ValueError as error:
    raise RuntimeError("DISCORD_GUILD_ID must be a positive numeric guild ID") from error
EXPORT_ROOT.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("discord-config-manager")
TARGET_GUILD = discord.Object(id=GUILD_ID)


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_name(value: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in value).strip("_") or "server"


def digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def record(identifier: int, fields: dict[str, Any], details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": str(identifier),
        **copy.deepcopy(fields),
        "_original": copy.deepcopy(fields),
        "_original_sha256": digest(fields),
        "details_read_only": details or {},
    }


def changed_fields(entry: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Only top-level edits relative to the unmodified original can be applied."""
    original = entry.get("_original")
    if not isinstance(original, dict) or digest(original) != entry.get("_original_sha256"):
        raise ValueError("missing/modified _original baseline or checksum")
    changes: dict[str, tuple[Any, Any]] = {}
    for key, before in original.items():
        if key not in entry:
            raise ValueError(f"missing editable key: {key}")
        if entry[key] != before:
            changes[key] = (before, entry[key])
    return changes


def id_string(value: Any, *, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("ID must be a string of digits")
    result = str(value)
    if not result.isdigit() or int(result) <= 0:
        raise ValueError(f"Invalid Discord ID: {value!r}")
    return result


def expect_bool(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError(f"Expected true/false, got {value!r}")
    return value


def expect_integer(value: Any, lower: int = 0, upper: int | None = None) -> int:
    if type(value) is not int or value < lower or (upper is not None and value > upper):
        raise ValueError(f"Expected integer in range [{lower}, {upper}], got {value!r}")
    return value


def expect_string(value: Any, *, maximum: int | None = None) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Expected string, got {value!r}")
    if maximum is not None and len(value) > maximum:
        raise ValueError(f"String exceeds {maximum} characters")
    return value


def permission_names(permissions: discord.Permissions) -> list[str]:
    return sorted(key for key, enabled in permissions if enabled)


def valid_permission_names() -> set[str]:
    return set(discord.Permissions.VALID_FLAGS)


def parse_permissions(value: Any) -> set[str]:
    if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
        raise ValueError("Permissions must be a list of permission-name strings")
    names = set(value)
    unknown = names - valid_permission_names()
    if unknown:
        raise ValueError(f"Unknown permission flag(s): {', '.join(sorted(unknown))}")
    if len(names) != len(value):
        raise ValueError("Duplicate permission names")
    return names


def editable_permissions(desired: Any, live: discord.Permissions) -> discord.Permissions:
    """Preserve raw permission bits unknown to the currently installed discord.py."""
    names = parse_permissions(desired)
    known_mask = 0
    for bit in discord.Permissions.VALID_FLAGS.values():
        known_mask |= int(bit)
    value = int(live.value) & ~known_mask
    for name in names:
        value |= int(discord.Permissions.VALID_FLAGS[name])
    return discord.Permissions(value)


def pair_to_lists(overwrite: discord.PermissionOverwrite) -> tuple[list[str], list[str]]:
    allowed, denied = overwrite.pair()
    return permission_names(allowed), permission_names(denied)


def overwrite_key(data: dict[str, Any]) -> tuple[str, str]:
    return (str(data["target_type"]), id_string(data["target_id"]))  # type: ignore[return-value]


def serialize_overwrites(channel: discord.abc.GuildChannel, guild_id: int) -> list[dict[str, Any]]:
    output = []
    for target, overwrite in channel.overwrites.items():
        target_type = "role" if (
            isinstance(target, discord.Role)
            or getattr(target, "type", None) is discord.Role
            or target.id == guild_id
        ) else "member"
        allow, deny = pair_to_lists(overwrite)
        output.append({
            "target_id": str(target.id),
            "target_type": target_type,
            "target_name_read_only": str(getattr(target, "name", target.id)),
            "allow": allow,
            "deny": deny,
        })
    return sorted(output, key=overwrite_key)


def canonical_overwrite(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ValueError("Permission overwrite must be an object")
    target_type = data.get("target_type")
    if target_type not in ("role", "member"):
        raise ValueError("Permission overwrite target_type must be 'role' or 'member'")
    allow = set(permission_names(editable_permissions(data.get("allow"), discord.Permissions.none())))
    deny = set(permission_names(editable_permissions(data.get("deny"), discord.Permissions.none())))
    if allow & deny:
        raise ValueError(f"Permission names cannot appear in both allow and deny: {allow & deny}")
    return {
        "target_id": id_string(data.get("target_id")),
        "target_type": target_type,
        "allow": sorted(allow),
        "deny": sorted(deny),
    }


def overwrites_map(data: Any) -> dict[tuple[str, str], dict[str, Any]]:
    if not isinstance(data, list):
        raise ValueError("overwrites must be a list")
    result = {}
    for raw in data:
        value = canonical_overwrite(raw)
        key = overwrite_key(value)
        if key in result:
            raise ValueError(f"Duplicate permission overwrite: {key}")
        result[key] = value
    return result


def make_overwrite(value: dict[str, Any]) -> discord.PermissionOverwrite:
    allow = editable_permissions(value["allow"], discord.Permissions.none())
    deny = editable_permissions(value["deny"], discord.Permissions.none())
    return discord.PermissionOverwrite.from_pair(allow, deny)


def emoji_info(emoji: discord.PartialEmoji | None) -> dict[str, str | None] | None:
    if emoji is None:
        return None
    return {
        "emoji_id": str(emoji.id) if emoji.id is not None else None,
        "emoji_name": emoji.name or None,
    }


def to_partial_emoji(data: Any) -> discord.PartialEmoji | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("Emoji must be null or {emoji_id, emoji_name}")
    emoji_id = id_string(data.get("emoji_id"), allow_none=True)
    name = data.get("emoji_name")
    if name is not None:
        expect_string(name)
    if not emoji_id and not name:
        return None
    return discord.PartialEmoji(name=name or ("emoji" if emoji_id else ""), id=int(emoji_id) if emoji_id else None)


def serialize_tag(tag: discord.ForumTag) -> dict[str, Any]:
    payload = emoji_info(tag.emoji) or {"emoji_id": None, "emoji_name": None}
    return {"id": str(tag.id), "name": tag.name, "moderated": tag.moderated, **payload}


def canonical_tags(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > 20:
        raise ValueError("available_tags must be a list of at most 20 tags")
    result: list[dict[str, Any]] = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Forum tags must be objects")
        identifier = id_string(item.get("id"), allow_none=True)
        if identifier is not None:
            if identifier in seen:
                raise ValueError("Duplicate forum tag ID")
            seen.add(identifier)
        name = expect_string(item.get("name"), maximum=20)
        if not name:
            raise ValueError("Forum tag names must not be blank")
        moderated = expect_bool(item.get("moderated"))
        emoji = emoji_info(to_partial_emoji({
            "emoji_id": item.get("emoji_id"),
            "emoji_name": item.get("emoji_name"),
        })) or {"emoji_id": None, "emoji_name": None}
        result.append({"id": identifier, "name": name, "moderated": moderated, **emoji})
    return result


def tag_update_already_applied(base: Any, wanted: Any, live: Any) -> bool:
    """Recognize an applied new tag despite its exported id:null placeholder."""
    baseline = canonical_tags(base)
    desired = canonical_tags(wanted)
    current = canonical_tags(live)
    if len(desired) != len(current):
        return False
    old_ids = {tag["id"] for tag in baseline if tag["id"] is not None}
    for expected, actual in zip(desired, current):
        if expected["id"] is None:
            if actual["id"] is None or actual["id"] in old_ids:
                return False
        elif expected["id"] != actual["id"]:
            return False
        if any(expected[key] != actual[key] for key in ("name", "moderated", "emoji_id", "emoji_name")):
            return False
    return True


def make_tags(raw: list[dict[str, Any]]) -> list[discord.ForumTag]:
    tags = []
    for data in raw:
        emoji = to_partial_emoji(data)
        tag = discord.ForumTag(name=data["name"], moderated=data["moderated"], emoji=emoji)
        if data["id"] is not None:
            tag.id = int(data["id"])
        tags.append(tag)
    return tags


def serialize_role(role: discord.Role) -> dict[str, Any]:
    fields = {
        "name": role.name,
        "permissions": permission_names(role.permissions),
        "color": role.colour.value,
        "hoist": role.hoist,
        "mentionable": role.mentionable,
        "position": role.position,
        "unicode_emoji": role.unicode_emoji,
    }
    details = {
        "managed": role.managed,
        "default_everyone_role": role.is_default(),
        "raw_permission_bits": str(role.permissions.value),
        "icon_url": str(role.icon.url) if role.icon else None,
        "created_at": role.created_at.isoformat(),
    }
    return record(role.id, fields, details)


def serialize_channel(channel: discord.abc.GuildChannel, guild_id: int) -> dict[str, Any]:
    fields: dict[str, Any] = {"name": channel.name, "position": channel.position}
    if not isinstance(channel, discord.CategoryChannel):
        fields["category_id"] = str(channel.category_id) if channel.category_id else None
    if hasattr(channel, "nsfw"):
        fields["nsfw"] = bool(channel.nsfw)
    fields["overwrites"] = serialize_overwrites(channel, guild_id)
    if isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
        fields.update({
            "topic": channel.topic or "",
            "slowmode_delay": channel.slowmode_delay,
            "default_auto_archive_duration": channel.default_auto_archive_duration,
            "default_thread_slowmode_delay": channel.default_thread_slowmode_delay,
        })
    if isinstance(channel, discord.ForumChannel):
        fields.update({
            "available_tags": [serialize_tag(tag) for tag in channel.available_tags],
            "default_reaction_emoji": emoji_info(channel.default_reaction_emoji),
            "default_sort_order": (
                channel.default_sort_order.value if channel.default_sort_order is not None else None
            ),
            "require_tag": bool(channel.flags.require_tag),
        })
        if channel.type == discord.ChannelType.forum:
            fields["default_layout"] = channel.default_layout.value
    if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        fields.update({
            "rtc_region": channel.rtc_region,
            "video_quality_mode": channel.video_quality_mode.value,
            "slowmode_delay": channel.slowmode_delay,
        })
    if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        fields.update({"bitrate": channel.bitrate, "user_limit": channel.user_limit})
    details = {
        "type": str(channel.type),
        "permissions_synced": channel.permissions_synced,
        "created_at": channel.created_at.isoformat(),
    }
    return record(channel.id, fields, details)


def serialize_thread(
    thread: discord.Thread, parent_lookup: dict[int, discord.abc.GuildChannel] | None = None
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "name": thread.name,
        "archived": thread.archived,
        "locked": thread.locked,
        "auto_archive_duration": thread.auto_archive_duration,
        "slowmode_delay": thread.slowmode_delay,
    }
    if thread.type == discord.ChannelType.private_thread:
        fields["invitable"] = thread.invitable
    parent = thread.parent
    if parent is None and parent_lookup is not None:
        parent = parent_lookup.get(thread.parent_id)
    if isinstance(parent, discord.ForumChannel):
        # Internal IDs preserve an applied tag even when a tag can't be resolved.
        fields["applied_tag_ids"] = [str(tag_id) for tag_id in thread._applied_tags]
        fields["pinned"] = bool(thread.flags.pinned)
    details = {
        "type": str(thread.type),
        "parent_id": str(thread.parent_id) if thread.parent_id else None,
        "owner_id": str(thread.owner_id) if thread.owner_id else None,
        "archive_timestamp": thread.archive_timestamp.isoformat() if thread.archive_timestamp else None,
        "created_at": thread.created_at.isoformat() if thread.created_at else None,
    }
    return record(thread.id, fields, details)


def serialize_member(member: discord.Member, guild_id: int) -> dict[str, Any]:
    role_ids = sorted((str(r.id) for r in member.roles if r.id != guild_id), key=int)
    return record(member.id, {"nickname": member.nick, "role_ids": role_ids}, {
        "username": member.name,
        "global_name": member.global_name,
        "display_name": member.display_name,
        "bot": member.bot,
        "pending": member.pending,
        "joined_at": member.joined_at.isoformat() if member.joined_at else None,
        "created_at": member.created_at.isoformat(),
    })


def write_csv(path: Path, headers: list[str], rows: list[list[Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(headers)
        writer.writerows(rows)


def write_id_list(path: Path, identifiers: list[str]) -> None:
    path.write_text("\n".join(identifiers) + ("\n" if identifiers else ""), encoding="utf-8")


async def fetch_all_threads(guild: discord.Guild, channels: list[Any]) -> tuple[list[discord.Thread], list[str]]:
    found: dict[int, discord.Thread] = {}
    warnings: list[str] = []
    try:
        for thread in await guild.active_threads():
            found[thread.id] = thread
    except discord.HTTPException as exc:
        warnings.append(f"Active threads were not completely retrieved: {exc}")
    for channel in channels:
        if isinstance(channel, discord.ForumChannel):
            try:
                async for thread in channel.archived_threads(limit=None):
                    found[thread.id] = thread
            except discord.HTTPException as exc:
                warnings.append(f"Archived forum/media posts in {channel.name} ({channel.id}) incomplete: {exc}")
        elif isinstance(channel, discord.TextChannel):
            try:
                async for thread in channel.archived_threads(limit=None):
                    found[thread.id] = thread
            except discord.HTTPException as exc:
                warnings.append(f"Public archived threads in {channel.name} ({channel.id}) incomplete: {exc}")
            try:
                async for thread in channel.archived_threads(private=True, limit=None):
                    found[thread.id] = thread
            except discord.HTTPException as exc:
                warnings.append(f"Private archived threads in {channel.name} ({channel.id}) incomplete: {exc}")
                try:
                    async for thread in channel.archived_threads(private=True, joined=True, limit=None):
                        found[thread.id] = thread
                    warnings.append(f"Only joined private archived threads may be included from {channel.name} ({channel.id}).")
                except discord.HTTPException:
                    pass
    return sorted(found.values(), key=lambda t: t.id), warnings


async def build_export(guild: discord.Guild, progress: Callable[[str], Awaitable[None]]) -> tuple[dict[str, Any], list[discord.Member]]:
    await progress("Retrieving roles and categories/channels...")
    roles = sorted(await guild.fetch_roles(), key=lambda r: (r.position, r.id))
    channels = sorted(await guild.fetch_channels(), key=lambda c: (c.position, c.id))
    await progress(f"Retrieved {len(roles)} roles and {len(channels)} channels/categories. Retrieving active and archived threads...")
    threads, warnings = await fetch_all_threads(guild, channels)
    await progress(f"Retrieved {len(threads)} accessible threads. Retrieving members...")
    members = []
    # Preserve the original member-ID export and member role/nickname data.
    async for member in guild.fetch_members(limit=None):
        members.append(member)
    members.sort(key=lambda m: m.id)
    channel_lookup = {c.id: c for c in channels}
    category_entries = [serialize_channel(c, guild.id) for c in channels if isinstance(c, discord.CategoryChannel)]
    channel_entries = [serialize_channel(c, guild.id) for c in channels if not isinstance(c, discord.CategoryChannel)]
    snapshot = {
        "schema_version": SCHEMA_VERSION,
        "exported_at_utc": now_utc(),
        "guild": {"id": str(guild.id), "name": guild.name, "description": guild.description},
        "how_to_edit": "Edit top-level fields on records; do NOT edit id, _original, or _original_sha256. Use /import_preview then /import_apply.",
        "roles": [serialize_role(r) for r in roles],
        "categories": category_entries,
        "channels": channel_entries,
        "threads": [serialize_thread(t, channel_lookup) for t in threads],
        "members": [serialize_member(m, guild.id) for m in members],
        "export_warnings": warnings,
        "scope_notes": [
            "IDs, original baselines, and hashes are immutable. Missing entries do not imply deletion.",
            "This is server configuration, NOT a backup of messages, attachments, or DMs.",
            "Forum tag IDs are preserved; a new tag has id: null.",
            "Role icons are described via icon_url but binary role icons cannot be edited from this JSON.",
            "Member username, global name, join time and other account properties are read-only.",
            "A thread may inherit permissions from its parent; thread-specific overwrites are not supported.",
        ],
    }
    return snapshot, members


def write_export(guild: discord.Guild, snapshot: dict[str, Any], members: list[discord.Member]) -> tuple[Path, Path]:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S-%f_UTC")
    prefix = f"{safe_name(guild.name)}_{guild.id}_{stamp}"
    folder = EXPORT_ROOT / prefix
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "server-config.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_id_list(folder / "all-member-ids.txt", [str(m.id) for m in members])
    write_csv(folder / "members.csv", [
        "user_id", "username", "global_name", "server_display_name", "server_nickname", "is_bot",
        "pending_membership_screening", "joined_at", "account_created_at", "role_ids",
    ], [
        [str(m.id), m.name, m.global_name or "", m.display_name, m.nick or "", m.bot,
         m.pending, m.joined_at.isoformat() if m.joined_at else "", m.created_at.isoformat(),
         "|".join(str(r.id) for r in m.roles if r.id != guild.id)]
        for m in members
    ])
    channel_recs = snapshot["categories"] + snapshot["channels"]
    write_id_list(folder / "all-channel-ids.txt", [r["id"] for r in channel_recs])
    write_id_list(folder / "all-role-ids.txt", [r["id"] for r in snapshot["roles"]])
    write_id_list(folder / "all-thread-ids.txt", [r["id"] for r in snapshot["threads"]])
    write_id_list(folder / "all-channel-and-thread-ids.txt", sorted(
        {r["id"] for r in channel_recs + snapshot["threads"]}, key=int
    ))
    active_records = [r for r in snapshot["threads"] if not r["archived"]]
    write_id_list(folder / "all-active-thread-ids.txt", [r["id"] for r in active_records])
    write_csv(folder / "active-threads.csv", [
        "thread_id", "name", "parent_channel_id", "type", "archived", "locked",
    ], [
        [r["id"], r["name"], r["details_read_only"]["parent_id"],
         r["details_read_only"]["type"], r["archived"], r["locked"]]
        for r in active_records
    ])
    # Legacy channel listing retained for consumers of the original script.
    write_csv(folder / "channels.csv", [
        "channel_id", "name", "type", "position", "parent_or_category_id", "nsfw",
    ], [
        [r["id"], r["name"], r["details_read_only"]["type"], r["position"],
         r.get("category_id") or "", r.get("nsfw", False)]
        for r in channel_recs
    ])
    write_csv(folder / "roles.csv", ["role_id", "name", "position", "color", "managed", "permissions"], [
        [r["id"], r["name"], r["position"], r["color"], r["details_read_only"]["managed"], "|".join(r["permissions"])]
        for r in snapshot["roles"]
    ])
    write_csv(folder / "channels-and-categories.csv", [
        "channel_id", "type", "name", "position", "category_id", "topic_or_guidelines", "nsfw", "overwrites"
    ], [
        [r["id"], r["details_read_only"]["type"], r["name"], r["position"], r.get("category_id", ""),
         r.get("topic", ""), r.get("nsfw", ""), json.dumps(r["overwrites"], ensure_ascii=False)]
        for r in channel_recs
    ])
    write_csv(folder / "forum-tags.csv", ["forum_id", "forum_name", "tag_id", "tag_name", "moderated", "emoji_id", "emoji_name"], [
        [r["id"], r["name"], t["id"], t["name"], t["moderated"], t["emoji_id"], t["emoji_name"]]
        for r in snapshot["channels"] for t in r.get("available_tags", [])
    ])
    write_csv(folder / "threads.csv", [
        "thread_id", "name", "type", "parent_channel_id", "archived", "locked", "applied_tag_ids"
    ], [
        [r["id"], r["name"], r["details_read_only"]["type"], r["details_read_only"]["parent_id"],
         r["archived"], r["locked"], "|".join(r.get("applied_tag_ids", []))]
        for r in snapshot["threads"]
    ])
    summary = [
        f"Guild: {guild.name} ({guild.id})", f"Exported UTC: {snapshot['exported_at_utc']}",
        f"Roles: {len(snapshot['roles'])}", f"Categories: {len(snapshot['categories'])}",
        f"Non-category channels: {len(snapshot['channels'])}", f"Threads (active and accessible archived): {len(snapshot['threads'])}",
        f"Members: {len(snapshot['members'])}", "", "Import ONLY server-config.json; the CSVs are reference files.",
        "Run /import_preview first; /import_apply applies at most N operations.",
        "", "Export completeness warnings:",
        *(snapshot["export_warnings"] or ["None reported by Discord."]),
    ]
    (folder / "export-summary.txt").write_text("\n".join(summary) + "\n", encoding="utf-8")
    archive = EXPORT_ROOT / f"{prefix}.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for file in sorted(folder.iterdir()):
            z.write(file, arcname=file.name)
    return folder, archive


@dataclass
class Operation:
    label: str
    changes: dict[str, tuple[Any, Any]]
    run: Callable[[], Awaitable[Any]]

    def describe(self) -> str:
        pieces = []
        for key, (old, new) in self.changes.items():
            old_str = json.dumps(old, ensure_ascii=False)
            new_str = json.dumps(new, ensure_ascii=False)
            if len(old_str) > 300:
                old_str = old_str[:300] + "...[truncated]"
            if len(new_str) > 300:
                new_str = new_str[:300] + "...[truncated]"
            pieces.append(f"  {key}: {old_str} -> {new_str}")
        return f"{self.label}\n" + "\n".join(pieces)


class ImportPlan:
    def __init__(self) -> None:
        self.operations: list[Operation] = []
        self.issues: list[str] = []
        self.already_applied: int = 0
        self.unchanged: int = 0

    def compare(self, label: str, key: str, base: Any, wanted: Any, live: Any) -> bool:
        if live == wanted:
            self.already_applied += 1
            return False
        if live != base:
            self.issues.append(f"CONFLICT {label}.{key}: live data changed since export; not overwriting it.")
            return False
        return True

    def add(self, op: Operation) -> None:
        self.operations.append(op)

    def text(self) -> str:
        lines = [
            "Discord configuration import plan", f"Generated UTC: {now_utc()}",
            f"Edit operations required: {len(self.operations)}",
            f"Already applied field changes: {self.already_applied}",
            f"Unchanged exported records: {self.unchanged}",
            f"Issues/conflicts (not applied): {len(self.issues)}", "",
        ]
        if self.issues:
            lines += ["ISSUES / CONFLICTS", *[f"- {issue}" for issue in self.issues], ""]
        lines += ["PROPOSED API OPERATIONS"]
        lines.extend(f"{index}. {op.describe()}" for index, op in enumerate(self.operations, 1))
        if not self.operations:
            lines.append("No changes needed.")
        return "\n".join(lines) + "\n"


def parse_records(document: dict[str, Any], section: str, plan: ImportPlan) -> list[tuple[dict[str, Any], dict[str, tuple[Any, Any]]]]:
    records = document.get(section)
    if not isinstance(records, list):
        raise ValueError(f"Missing '{section}' list in JSON")
    seen_ids = set()
    relevant = []
    for item in records:
        if not isinstance(item, dict):
            plan.issues.append(f"INVALID {section}: an entry is not an object")
            continue
        try:
            identifier = id_string(item.get("id"))
            if identifier in seen_ids:
                raise ValueError(f"Duplicate ID {identifier}")
            seen_ids.add(identifier)
            changes = changed_fields(item)
            if changes:
                relevant.append((item, changes))
            else:
                plan.unchanged += 1
        except ValueError as exc:
            plan.issues.append(f"INVALID {section} entry {item.get('id', '<missing>')}: {exc}")
    return relevant


def validate_field(key: str, value: Any, channel: Any = None) -> Any:
    if key in {"name"}:
        maximum = 100
        result = expect_string(value, maximum=maximum)
        if not result:
            raise ValueError("Name must not be blank")
        return result
    if key == "topic":
        return expect_string(value, maximum=4096 if isinstance(channel, discord.ForumChannel) else 1024)
    if key in {"hoist", "mentionable", "nsfw", "archived", "locked", "invitable", "pinned", "require_tag"}:
        return expect_bool(value)
    if key == "position":
        return expect_integer(value)
    if key == "color":
        return expect_integer(value, 0, 0xFFFFFF)
    if key == "bitrate":
        return expect_integer(value, 8000)
    if key == "user_limit":
        return expect_integer(value, 0, 99)
    if key in {"slowmode_delay", "default_thread_slowmode_delay"}:
        return expect_integer(value, 0, 21600)
    if key == "default_auto_archive_duration" or key == "auto_archive_duration":
        if value not in (60, 1440, 4320, 10080) or type(value) is not int:
            raise ValueError("Auto-archive duration must be 60, 1440, 4320, or 10080")
        return value
    if key in {"category_id", "parent_id"}:
        return id_string(value, allow_none=True)
    if key == "rtc_region":
        return None if value is None else expect_string(value)
    if key == "default_layout":
        return discord.ForumLayoutType(expect_integer(value)).value
    if key == "default_sort_order":
        return None if value is None else discord.ForumOrderType(expect_integer(value)).value
    if key == "video_quality_mode":
        return discord.VideoQualityMode(expect_integer(value)).value
    if key == "default_reaction_emoji":
        return emoji_info(to_partial_emoji(value))
    if key == "permissions":
        return permission_names(editable_permissions(value, discord.Permissions.none()))
    if key == "unicode_emoji":
        return None if value is None else expect_string(value)
    if key == "available_tags":
        return canonical_tags(value)
    if key == "overwrites":
        return value
    if key == "role_ids" or key == "applied_tag_ids":
        if not isinstance(value, list):
            raise ValueError(f"{key} must be a list of IDs")
        parsed = [id_string(x) for x in value]
        if len(set(parsed)) != len(parsed):
            raise ValueError(f"Duplicate IDs in {key}")
        if key == "applied_tag_ids" and len(parsed) > 5:
            raise ValueError("At most five applied tags per forum thread")
        return parsed
    if key == "nickname":
        return None if value is None else expect_string(value, maximum=32)
    raise ValueError(f"Field {key!r} is not supported for import")


def validate_tag_references(base: Any, wanted: Any) -> None:
    base_tags = canonical_tags(base)
    wanted_tags = canonical_tags(wanted)
    base_ids = {t["id"] for t in base_tags}
    for tag in wanted_tags:
        if tag["id"] is not None and tag["id"] not in base_ids:
            raise ValueError(f"New tag {tag['name']!r} has an ID not present in the original export. Use null to create a new tag.")


async def plan_role_changes(guild: discord.Guild, live_roles: dict[int, discord.Role], records: list[Any], plan: ImportPlan) -> None:
    for item, edited in records:
        identifier = int(item["id"])
        role = live_roles.get(identifier)
        if role is None:
            plan.issues.append(f"MISSING role {identifier}: objects are not recreated")
            continue
        if role.managed or role.is_default():
            # @everyone permissions can be updated but @everyone name, icon and position can't.
            blocked = set(edited) - ({"permissions"} if role.is_default() else set())
            if blocked or role.managed:
                plan.issues.append(f"READ-ONLY role {role.name} ({identifier}): managed/default role restrictions")
                continue
        live = serialize_role(role)
        kwargs: dict[str, Any] = {}
        field_diffs = {}
        for key, (before, wanted) in edited.items():
            try:
                if key not in live["_original"]:
                    raise ValueError("field not supported for this role")
                wanted = validate_field(key, wanted)
                # Positions may shift if earlier roles are moved. The planner reports current state.
                if not plan.compare(f"role {role.name} ({identifier})", key, before, wanted, live[key]):
                    continue
                field_diffs[key] = (live[key], wanted)
                if key == "color":
                    kwargs["colour"] = wanted
                elif key == "permissions":
                    kwargs["permissions"] = editable_permissions(wanted, role.permissions)
                elif key == "unicode_emoji":
                    kwargs["display_icon"] = wanted
                else:
                    kwargs[key] = wanted
            except (ValueError, TypeError) as exc:
                plan.issues.append(f"INVALID role {role.name} ({identifier}).{key}: {exc}")
        if kwargs:
            async def run(role: discord.Role = role, kwargs: dict[str, Any] = kwargs) -> None:
                await role.edit(**kwargs, reason=AUDIT_REASON)
            plan.add(Operation(f"ROLE {role.name} ({identifier})", field_diffs, run))


async def plan_overwrite_changes(
    guild: discord.Guild,
    channel: discord.abc.GuildChannel,
    live_roles: dict[int, discord.Role],
    base: Any,
    wanted: Any,
    plan: ImportPlan,
) -> None:
    label = f"permissions {channel.name} ({channel.id})"
    try:
        baseline_map = overwrites_map(base)
        desired_map = overwrites_map(wanted)
        live_map = overwrites_map(serialize_overwrites(channel, guild.id))
    except ValueError as exc:
        plan.issues.append(f"INVALID {label}: {exc}")
        return
    for key in sorted(set(baseline_map) | set(desired_map)):
        old = baseline_map.get(key)
        new = desired_map.get(key)
        if old == new:
            continue
        actual = live_map.get(key)
        if not plan.compare(label, f"{key[0]}:{key[1]}", old, new, actual):
            continue
        try:
            target_type, target_id_str = key
            target_id = int(target_id_str)
            if target_type == "role":
                target = live_roles.get(target_id)
                if target is None:
                    raise ValueError("Role target no longer exists")
            else:
                target = guild.get_member(target_id)
                if target is None:
                    target = await guild.fetch_member(target_id)
            overwrite = make_overwrite(new) if new is not None else None
            async def run(
                channel: discord.abc.GuildChannel = channel,
                target: discord.Role | discord.Member = target,
                overwrite: discord.PermissionOverwrite | None = overwrite,
            ) -> None:
                await channel.set_permissions(target, overwrite=overwrite, reason=AUDIT_REASON)
            plan.add(Operation(f"OVERWRITE {label} -> {target_type} {target_id}", {"overwrite": (actual, new)}, run))
        except (discord.HTTPException, ValueError, TypeError) as exc:
            plan.issues.append(f"CANNOT APPLY {label} {key}: {exc}")


async def plan_channel_changes(
    guild: discord.Guild,
    live_channels: dict[int, discord.abc.GuildChannel],
    live_roles: dict[int, discord.Role],
    records: list[Any],
    plan: ImportPlan,
) -> None:
    for item, edited in records:
        identifier = int(item["id"])
        channel = live_channels.get(identifier)
        if channel is None:
            plan.issues.append(f"MISSING channel/category {identifier}: objects are not recreated")
            continue
        old_type = item.get("details_read_only", {}).get("type")
        if old_type != str(channel.type):
            plan.issues.append(f"TYPE CHANGED {identifier}: exported as {old_type}, now {channel.type}; skipped")
            continue
        live = serialize_channel(channel, guild.id)
        kwargs: dict[str, Any] = {}
        diffs: dict[str, tuple[Any, Any]] = {}
        for key, (before, wanted) in edited.items():
            if key == "overwrites":
                continue
            try:
                if key not in live["_original"]:
                    raise ValueError("field not supported for this channel type")
                wanted = validate_field(key, wanted, channel)
                if key == "available_tags":
                    validate_tag_references(before, wanted)
                    # Discord assigns an ID to a tag exported with id:null.
                    # Recognize that result on subsequent incremental imports.
                    if tag_update_already_applied(before, wanted, live[key]):
                        plan.already_applied += 1
                        continue
                    # A tag update sends the full tag list; concurrent updates must be detected.
                if not plan.compare(f"channel {channel.name} ({identifier})", key, before, wanted, live[key]):
                    continue
                diffs[key] = (live[key], wanted)
                if key == "category_id":
                    category = live_channels.get(int(wanted)) if wanted else None
                    if wanted and not isinstance(category, discord.CategoryChannel):
                        raise ValueError("category_id does not refer to a category in this guild")
                    kwargs["category"] = category
                elif key == "default_reaction_emoji":
                    kwargs[key] = to_partial_emoji(wanted)
                elif key == "default_layout":
                    kwargs[key] = discord.ForumLayoutType(wanted)
                elif key == "default_sort_order":
                    kwargs[key] = discord.ForumOrderType(wanted) if wanted is not None else None
                elif key == "video_quality_mode":
                    kwargs[key] = discord.VideoQualityMode(wanted)
                elif key == "available_tags":
                    kwargs[key] = make_tags(wanted)
                else:
                    kwargs[key] = wanted
            except (ValueError, TypeError) as exc:
                diffs.pop(key, None)
                plan.issues.append(f"INVALID channel {channel.name} ({identifier}).{key}: {exc}")
        if kwargs:
            async def run(channel: discord.abc.GuildChannel = channel, kwargs: dict[str, Any] = kwargs) -> None:
                await channel.edit(**kwargs, reason=AUDIT_REASON)
            plan.add(Operation(f"CHANNEL/CATEGORY {channel.name} ({identifier})", diffs, run))
        if "overwrites" in edited:
            before, wanted = edited["overwrites"]
            await plan_overwrite_changes(guild, channel, live_roles, before, wanted, plan)


async def plan_thread_changes(
    client: discord.Client,
    live_channels: dict[int, discord.abc.GuildChannel],
    records: list[Any],
    plan: ImportPlan,
) -> None:
    for item, edited in records:
        identifier = int(item["id"])
        try:
            thread = await client.fetch_channel(identifier)
            if not isinstance(thread, discord.Thread) or thread.guild.id != GUILD_ID:
                raise ValueError("ID is not a thread in the configured guild")
        except (discord.HTTPException, ValueError) as exc:
            plan.issues.append(f"MISSING/INACCESSIBLE thread {identifier}: {exc}")
            continue
        if item.get("details_read_only", {}).get("type") != str(thread.type):
            plan.issues.append(f"TYPE CHANGED thread {identifier}; skipped")
            continue
        live = serialize_thread(thread, live_channels)
        kwargs: dict[str, Any] = {}
        diffs = {}
        for key, (before, wanted) in edited.items():
            try:
                if key not in live["_original"]:
                    raise ValueError("field not supported for this thread type")
                wanted = validate_field(key, wanted, thread)
                if not plan.compare(f"thread {thread.name} ({identifier})", key, before, wanted, live[key]):
                    continue
                if key == "applied_tag_ids":
                    parent_id = thread.parent_id
                    parent = live_channels.get(parent_id)
                    if not isinstance(parent, discord.ForumChannel):
                        raise ValueError("Parent forum/media channel not accessible")
                    known = {str(tag.id) for tag in parent.available_tags}
                    invalid = set(wanted) - known
                    if invalid:
                        raise ValueError(f"Unknown forum tag IDs: {sorted(invalid)}. Export again after creating tags.")
                    kwargs["applied_tags"] = [discord.Object(id=int(tag_id)) for tag_id in wanted]
                else:
                    kwargs[key] = wanted
                diffs[key] = (live[key], wanted)
            except (ValueError, TypeError) as exc:
                plan.issues.append(f"INVALID thread {thread.name} ({identifier}).{key}: {exc}")
        if kwargs:
            async def run(thread: discord.Thread = thread, kwargs: dict[str, Any] = kwargs) -> None:
                await thread.edit(**kwargs, reason=AUDIT_REASON)
            plan.add(Operation(f"THREAD {thread.name} ({identifier})", diffs, run))


async def plan_member_changes(
    guild: discord.Guild,
    live_roles: dict[int, discord.Role],
    records: list[Any],
    plan: ImportPlan,
) -> None:
    for item, edited in records:
        identifier = int(item["id"])
        try:
            member = await guild.fetch_member(identifier)
        except discord.HTTPException as exc:
            plan.issues.append(f"MISSING/INACCESSIBLE member {identifier}: {exc}")
            continue
        live = serialize_member(member, guild.id)
        for key, (before, wanted) in edited.items():
            try:
                if key not in live["_original"]:
                    raise ValueError("field not supported for this member")
                wanted = validate_field(key, wanted)
                if key == "nickname":
                    if not plan.compare(f"member {member.name} ({identifier})", key, before, wanted, live[key]):
                        continue
                    async def run(member: discord.Member = member, wanted: str | None = wanted) -> None:
                        await member.edit(nick=wanted, reason=AUDIT_REASON)
                    plan.add(Operation(f"MEMBER NICKNAME {member.name} ({identifier})", {key: (live[key], wanted)}, run))
                if key == "role_ids":
                    # Treat each role assignment separately. A successful add/remove
                    # must not block a later import from applying the remaining roles.
                    base_set, desired_set, live_set = set(before), set(wanted), set(live[key])
                    for target_id in sorted(base_set ^ desired_set, key=int):
                        should_have = target_id in desired_set
                        currently_has = target_id in live_set
                        if should_have == currently_has:
                            plan.already_applied += 1
                            continue
                        role = live_roles.get(int(target_id))
                        if role is None or role.managed or role.is_default():
                            plan.issues.append(f"MEMBER {identifier}: role {target_id} missing, managed, or default; cannot change")
                            continue
                        if should_have:
                            async def run(member: discord.Member = member, role: discord.Role = role) -> None:
                                await member.add_roles(role, reason=AUDIT_REASON)
                            plan.add(Operation(f"MEMBER ADD ROLE {member.name} ({identifier})", {"role_id": (None, target_id)}, run))
                        else:
                            async def run(member: discord.Member = member, role: discord.Role = role) -> None:
                                await member.remove_roles(role, reason=AUDIT_REASON)
                            plan.add(Operation(f"MEMBER REMOVE ROLE {member.name} ({identifier})", {"role_id": (target_id, None)}, run))
            except (ValueError, TypeError) as exc:
                plan.issues.append(f"INVALID member {identifier}.{key}: {exc}")


async def create_import_plan(guild: discord.Guild, client: discord.Client, document: dict[str, Any]) -> ImportPlan:
    if document.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported snapshot schema. Expected {SCHEMA_VERSION}.")
    if not isinstance(document.get("guild"), dict) or id_string(document["guild"].get("id")) != str(guild.id):
        raise ValueError("Guild ID mismatch: refusing to import another server's JSON")
    plan = ImportPlan()
    role_records = parse_records(document, "roles", plan)
    category_records = parse_records(document, "categories", plan)
    channel_records = parse_records(document, "channels", plan)
    thread_records = parse_records(document, "threads", plan)
    member_records = parse_records(document, "members", plan)
    # Fresh data prevents applying edits against a stale gateway cache.
    roles = {r.id: r for r in await guild.fetch_roles()}
    channels = {c.id: c for c in await guild.fetch_channels()}
    await plan_role_changes(guild, roles, role_records, plan)
    await plan_channel_changes(guild, channels, roles, category_records, plan)
    await plan_channel_changes(guild, channels, roles, channel_records, plan)
    await plan_thread_changes(client, channels, thread_records, plan)
    await plan_member_changes(guild, roles, member_records, plan)
    return plan


def save_report(kind: str, text: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S-%f")
    path = EXPORT_ROOT / f"{kind}_{stamp}.txt"
    path.write_text(text, encoding="utf-8")
    return path


async def reply_with_file(interaction: discord.Interaction, message: str, path: Path) -> None:
    try:
        await interaction.edit_original_response(
            content=message,
            attachments=[discord.File(path, filename=path.name)],
        )
    except discord.HTTPException:
        await interaction.edit_original_response(content=message + f"\nCould not attach file; saved locally: `{path}`", attachments=[])


def get_admin_guild(interaction: discord.Interaction) -> discord.Guild | None:
    guild = interaction.guild
    if not isinstance(guild, discord.Guild) or guild.id != GUILD_ID:
        return None
    user = interaction.user
    if not isinstance(user, discord.Member) or not user.guild_permissions.administrator:
        return None
    return guild


class ExportClient(discord.Client):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        setattr(intents, "members", True)
        # Opt-in: lets /server_export_everything save other people's message text.
        # Turn on "Message Content Intent" in the Discord Developer Portal (Bot tab) first,
        # or Discord refuses the connection.
        if os.getenv("ROSY_MESSAGE_CONTENT_INTENT", "").strip().lower() in {"1", "true", "yes", "on"}:
            intents.message_content = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.export_lock = asyncio.Lock()
        self.import_lock = asyncio.Lock()
        self.amity_service = None

    async def setup_hook(self) -> None:
        if self.amity_service is not None:
            await self.amity_service.setup()
        import rosy_gate
        self.access_task = rosy_gate.start(self)
        commands = await self.tree.sync(guild=TARGET_GUILD)
        logger.info("Synced %s slash commands to guild %s", len(commands), GUILD_ID)
        if self.amity_service is not None and self.amity_service.command_guild_id != GUILD_ID:
            other_guild = discord.Object(id=self.amity_service.command_guild_id)
            other_commands = await self.tree.sync(guild=other_guild)
            logger.info("Synced %s Amity slash commands to guild %s", len(other_commands), other_guild.id)

    async def close(self) -> None:
        task = getattr(self, "access_task", None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self.amity_service is not None:
            await self.amity_service.close()
        await super().close()


client = ExportClient()


@client.event
async def on_ready() -> None:
    logger.info("Logged in as %s (%s). Guild: %s", client.user, client.user.id if client.user else "?", GUILD_ID)
    logger.info("Commands: /export_ids, /import_preview, /import_apply")
    if client.amity_service is not None:
        await client.amity_service.on_ready()


@client.tree.command(name="export_ids", description="Export all accessible server configuration, members and thread IDs as JSON + CSV.", guild=TARGET_GUILD)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def export_ids(interaction: discord.Interaction) -> None:
    guild = get_admin_guild(interaction)
    if guild is None:
        await interaction.response.send_message("This command requires an administrator in the configured server.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    if client.export_lock.locked():
        await interaction.edit_original_response(content="An export is already running.")
        return
    async with client.export_lock:
        try:
            async def progress(message: str) -> None:
                try:
                    await interaction.edit_original_response(content=message)
                except discord.HTTPException:
                    logger.info("Export status (interaction expired): %s", message)
            snapshot, members = await build_export(guild, progress)
            folder, archive = write_export(guild, snapshot, members)
            message = (
                f"Exported **{len(snapshot['roles'])} roles**, **{len(snapshot['categories'])} categories**, "
                f"**{len(snapshot['channels'])} channels**, **{len(snapshot['threads'])} threads** "
                f"and **{len(members)} members**.\n"
                f"Edit `server-config.json` inside the ZIP, then use `/import_preview` and `/import_apply`.\n"
                f"Local ZIP: `{archive}`"
            )
            if snapshot["export_warnings"]:
                message += f"\n**Warning:** {len(snapshot['export_warnings'])} thread-coverage issue(s). See export-summary.txt."
            await reply_with_file(interaction, message, archive)
        except discord.Forbidden as exc:
            logger.exception("Forbidden during export")
            await interaction.edit_original_response(content=(
                f"Export blocked by permissions: {exc}. Ensure Server Members Intent is enabled "
                "and the bot can view channels and manage/read threads."
            ))
        except Exception as exc:
            logger.exception("Export failed")
            await interaction.edit_original_response(content=f"Export failed: {type(exc).__name__}: {exc}")


async def load_import_attachment(attachment: discord.Attachment) -> dict[str, Any]:
    if not attachment.filename.lower().endswith(".json"):
        raise ValueError("Upload the edited server-config.json (not the ZIP or a CSV).")
    if attachment.size > MAX_IMPORT_BYTES:
        raise ValueError(f"JSON exceeds the configured {MAX_IMPORT_BYTES:,}-byte limit.")
    raw = await attachment.read()
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("JSON is too large")
    document = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(document, dict):
        raise ValueError("JSON root must be an object")
    return document


@client.tree.command(name="import_preview", description="Dry-run an edited server-config.json; no changes are made.", guild=TARGET_GUILD)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.describe(file="Edited server-config.json from /export_ids")
async def import_preview(interaction: discord.Interaction, file: discord.Attachment) -> None:
    guild = get_admin_guild(interaction)
    if guild is None:
        await interaction.response.send_message("This command requires an administrator in the configured server.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        document = await load_import_attachment(file)
        plan = await create_import_plan(guild, client, document)
        path = save_report("import-preview", plan.text())
        await reply_with_file(interaction, (
            f"**Dry run:** {len(plan.operations)} edit operation(s) needed; "
            f"{len(plan.issues)} issue(s)/conflict(s); {plan.already_applied} already-applied field(s). "
            "No changes made. Review the attached plan before applying."
        ), path)
    except Exception as exc:
        logger.exception("Import preview failed")
        await interaction.edit_original_response(content=f"Import preview failed: {type(exc).__name__}: {exc}")


@client.tree.command(name="import_apply", description="Apply a limited batch of edits from an already reviewed JSON file.", guild=TARGET_GUILD)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.describe(
    file="Exactly the edited server-config.json reviewed with /import_preview",
    max_edits="Maximum API updates this run (1-100, default 25); rerun to continue",
)
async def import_apply(
    interaction: discord.Interaction,
    file: discord.Attachment,
    max_edits: app_commands.Range[int, 1, 100] = 25,
) -> None:
    guild = get_admin_guild(interaction)
    if guild is None:
        await interaction.response.send_message("This command requires an administrator in the configured server.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    if client.import_lock.locked():
        await interaction.edit_original_response(content="An import is already running; cannot start a second one.")
        return
    async with client.import_lock:
        try:
            document = await load_import_attachment(file)
            plan = await create_import_plan(guild, client, document)
            completed, failed = 0, 0
            report = [plan.text(), "", "APPLY LOG", f"Started UTC: {now_utc()}"]
            for op in plan.operations[:max_edits]:
                try:
                    await op.run()
                    completed += 1
                    report.append(f"OK {op.label}")
                    logger.info("Applied: %s", op.label)
                except discord.HTTPException as exc:
                    failed += 1
                    report.append(f"FAIL {op.label}: HTTP {exc.status}: {exc}")
                    logger.warning("Failed %s: %s", op.label, exc)
                except Exception as exc:
                    failed += 1
                    report.append(f"FAIL {op.label}: {type(exc).__name__}: {exc}")
                    logger.exception("Failed operation %s", op.label)
                if EDIT_DELAY_SECONDS > 0:
                    await asyncio.sleep(EDIT_DELAY_SECONDS)
            remaining = max(0, len(plan.operations) - int(max_edits))
            report += [
                "", f"Succeeded: {completed}", f"Failed: {failed}",
                f"Deferred operations: {remaining}", f"Initial issues/conflicts: {len(plan.issues)}",
                f"Finished UTC: {now_utc()}",
                "Re-run /import_preview against this same file to see remaining edits.",
            ]
            path = save_report("import-result", "\n".join(report) + "\n")
            await reply_with_file(interaction, (
                f"Applied **{completed}** edit operation(s), **{failed}** failed; "
                f"**{remaining}** deferred by `max_edits`; **{len(plan.issues)}** issue(s)/conflict(s). "
                "Re-run `/import_preview` with the same JSON to confirm what remains."
            ), path)
        except Exception as exc:
            logger.exception("Import apply failed")
            await interaction.edit_original_response(content=f"Import failed: {type(exc).__name__}: {exc}")


# Register Rosehaven JSON publishing and channel management commands.
# Register before client.run so setup_hook syncs all commands to Discord.
from rosehaven_extension import register_rosehaven
register_rosehaven(client, GUILD_ID)

# Integrate Amity's original QOTD/art webhooks + X jobs into this same bot.
# The legacy Amity Discord client must not run separately.
from amity_engagement.integration import register_amity
client.amity_service = register_amity(client, GUILD_ID)

def _single_instance_lock():
    """Refuse to start a second Rosy from this folder (two bots on one token
    double every command, QOTD post and Rosehaven delivery)."""
    import fcntl
    handle = open(Path(__file__).resolve().parent / ".rosy.lock", "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        logger.error("Another Rosy is already running from this folder. Not starting a second one.")
        raise SystemExit(1)
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


if __name__ == "__main__":
    _instance_lock = _single_instance_lock()
    try:
        client.run(TOKEN, log_handler=None)
    except KeyboardInterrupt:
        logger.info("Bot stopped")
