"""Rosy publish safety: ask before reusing or overwriting earlier posts, and keep
a per-pass ledger of every message link Rosy posts.

What this adds to the Rosehaven publisher (rosehaven_extension.py):

* Before /publish starts, Rosy checks the selected pass against its saved
  records and against Discord. If anything from an earlier run exists (saved
  posts, saved forum threads, broken records like a thread mapping with no
  starter, or old Rosy posts/threads that are no longer tracked) it shows a
  report and asks: Continue, Overwrite, Overwrite + delete old posts, or Cancel.
  Nothing is changed until a button is pressed, and deletion needs a second
  confirmation.
* Every posted message is also written to publication_state/posted-ledger.json,
  grouped by pass (the uploaded JSON file name). The ledger survives other
  passes being overwritten, and /publish_export downloads it as JSON + CSV.
  Overwriting a pass archives and erases that pass's ledger entries; a full
  /publish_reset archives and erases the whole ledger.

Installed by two small hooks in rosehaven_extension.py (see
scripts/apply_publish_safety.py, which adds them without touching other edits).
"""
from __future__ import annotations

import asyncio
import copy
import csv
import io
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from uuid import uuid4

import discord
from discord import app_commands

LOGGER = logging.getLogger("rosy-publish-safety")
UNFINISHED = {"ready", "running", "paused", "blocked", "error"}
HISTORY_SLACK = 600          # extra messages scanned per channel before falling back to single fetches
UNTRACKED_SCAN_LIMIT = 500   # recent messages checked in fixed channels/threads
VIEW_TIMEOUT = 600           # seconds to answer the prompt (slash tokens last 15 minutes)


def _rx():
    import rosehaven_extension as rx  # imported lazily: this module is loaded from inside it
    return rx


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pass_label(document: dict[str, Any], file_name: str = "") -> str:
    """Stable, readable name for a pass: source.pass_id, else the uploaded file name."""
    source = document.get("source") if isinstance(document.get("source"), dict) else {}
    base = str(source.get("pass_id") or "").strip()
    if not base and file_name:
        base = re.sub(r"\.json$", "", file_name.strip(), flags=re.I)
        base = re.sub(r"[ _]?\(\d+\)$", "", base)  # "file (1).json" downloads
    if not base:
        base = str(source.get("pass_name") or source.get("document_title") or "unnamed-pass")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", base).strip("-").lower()
    return slug[:90] or "unnamed-pass"


# --------------------------------------------------------------------------------------
# Ledger
# --------------------------------------------------------------------------------------
class Ledger:
    """Per-pass record of posted messages. Separate from the publisher registry."""

    def __init__(self, path: Path, guild_id: int):
        self.path = Path(path)
        self.guild_id = str(guild_id)
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            data = {}
        data.setdefault("schema_version", 1)
        data.setdefault("guild_id", self.guild_id)
        for section in ("key_pass", "destination_pass", "passes"):
            if not isinstance(data.get(section), dict):
                data[section] = {}
        self.data = data

    def save(self) -> None:
        _rx().write_json(self.path, self.data)

    def bucket(self, label: str, file_name: str = "") -> dict[str, Any]:
        b = self.data["passes"].setdefault(label, {"label": label, "file_name": file_name,
                                                   "created_utc": now_iso(), "messages": {},
                                                   "jobs": []})
        b.setdefault("messages", {})
        b.setdefault("jobs", [])
        if file_name:
            b["file_name"] = file_name
        return b

    def pass_for(self, key: str, destination: str | None = None) -> str:
        if key in self.data["key_pass"]:
            return self.data["key_pass"][key]
        if destination and destination in self.data["destination_pass"]:
            return self.data["destination_pass"][destination]
        return "unassigned"

    def claim(self, label: str, file_name: str, plan: Any) -> None:
        """Map this pass's message keys and destinations to the pass; move any
        existing records for those keys into its bucket."""
        bucket = self.bucket(label, file_name)
        for step in getattr(plan, "steps", []):
            if getattr(step, "destination", None):
                self.data["destination_pass"][step.destination] = label
            if getattr(step, "kind", "") != "send":
                continue
            old = self.data["key_pass"].get(step.key)
            self.data["key_pass"][step.key] = label
            if old and old != label:
                moved = self.data["passes"].get(old, {}).get("messages", {}).pop(step.key, None)
                if moved is not None:
                    bucket["messages"][step.key] = moved
        unassigned = self.data["passes"].get("unassigned", {}).get("messages", {})
        for key in [k for k in unassigned if self.data["key_pass"].get(k) == label]:
            bucket["messages"][key] = unassigned.pop(key)
        bucket["updated_utc"] = now_iso()
        self._drop_empty(keep=label)
        self.save()

    def note_job(self, label: str, job_id: str) -> None:
        bucket = self.bucket(label)
        if job_id not in bucket["jobs"]:
            bucket["jobs"].append(job_id)
            self.save()

    def record(self, step: Any, message: Any) -> None:
        label = self.pass_for(step.key, step.destination)
        bucket = self.bucket(label)
        channel = getattr(message, "channel", None)
        bucket["messages"][step.key] = {
            "url": getattr(message, "jump_url", ""), "message_id": str(message.id),
            "channel_id": str(getattr(channel, "id", "")), "resource": step.resource,
            "destination": step.destination, "stage": step.stage,
            "anchor": step.anchor, "recorded_utc": now_iso(),
        }
        bucket["updated_utc"] = now_iso()
        self.save()

    def backfill(self, registry: dict[str, Any]) -> int:
        """Put registry messages that are in no bucket into their mapped pass (or 'unassigned')."""
        known = {k for b in self.data["passes"].values() for k in b.get("messages", {})}
        added = 0
        for key, rec in registry.get("messages", {}).items():
            if key in known or not isinstance(rec, dict):
                continue
            label = self.pass_for(key, rec.get("destination"))
            self.bucket(label)["messages"][key] = {
                "url": rec.get("url", ""), "message_id": str(rec.get("message_id", "")),
                "channel_id": str(rec.get("channel_id", "")), "resource": rec.get("resource"),
                "destination": rec.get("destination"), "stage": rec.get("stage"),
                "recorded_utc": rec.get("updated_utc") or now_iso(), "backfilled": True,
            }
            added += 1
        if added:
            self.save()
        return added

    def remove_keys(self, keys: set[str]) -> dict[str, dict[str, Any]]:
        removed: dict[str, dict[str, Any]] = {}
        for label, bucket in self.data["passes"].items():
            for key in [k for k in bucket.get("messages", {}) if k in keys]:
                removed[key] = dict(bucket["messages"].pop(key), pass_label=label)
        if removed:
            self.save()
        return removed

    def _drop_empty(self, keep: str = "") -> None:
        for label in [l for l, b in self.data["passes"].items()
                      if l != keep and not b.get("messages") and not b.get("jobs")]:
            del self.data["passes"][label]

    def export(self, label: str = "", registry: dict[str, Any] | None = None) -> dict[str, Any]:
        labels = [label] if label else list(self.data["passes"])
        out = []
        for name in labels:
            bucket = self.data["passes"].get(name)
            if bucket is None:
                continue
            documents: dict[str, dict[str, Any]] = {}
            for key, rec in bucket.get("messages", {}).items():
                doc = documents.setdefault(rec.get("resource") or "(none)", {
                    "resource": rec.get("resource"), "destination": rec.get("destination"),
                    "first_url": rec.get("url"), "messages": []})
                doc["messages"].append({"key": key, **rec})
            threads = []
            if registry:
                dests = {r.get("destination") for r in bucket.get("messages", {}).values()}
                for dkey, d in registry.get("destinations", {}).items():
                    if dkey.split("::", 1)[0] in dests and isinstance(d, dict):
                        threads.append({"registry_key": dkey, **d,
                                        "url": f"https://discord.com/channels/{self.guild_id}/{d.get('thread_id')}"})
            out.append({"pass": name, "file_name": bucket.get("file_name", ""),
                        "jobs": bucket.get("jobs", []),
                        "message_count": len(bucket.get("messages", {})),
                        "updated_utc": bucket.get("updated_utc"),
                        "forum_threads": threads, "documents": list(documents.values())})
        return {"format": "rosy-posted-links-v1", "exported_utc": now_iso(),
                "guild_id": self.guild_id, "passes": out}

    @staticmethod
    def export_csv(exported: dict[str, Any]) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["pass", "resource", "destination", "stage", "key", "url", "channel_id", "message_id"])
        for p in exported["passes"]:
            for doc in p["documents"]:
                for m in doc["messages"]:
                    w.writerow([p["pass"], m.get("resource") or "", m.get("destination") or "",
                                m.get("stage") or "", m["key"], m.get("url") or "",
                                m.get("channel_id") or "", m.get("message_id") or ""])
        return buf.getvalue()


_LEDGERS: dict[int, Ledger] = {}


def get_ledger(service: Any) -> Ledger:
    ledger = _LEDGERS.get(id(service))
    if ledger is None:
        ledger = Ledger(_rx().ROOT / "posted-ledger.json", service.guild_id)
        try:
            ledger.backfill(service.registry)
        except Exception:
            LOGGER.exception("Ledger backfill failed")
        _LEDGERS[id(service)] = ledger
    return ledger


# --------------------------------------------------------------------------------------
# What a pass owns in the registry (pure, testable)
# --------------------------------------------------------------------------------------
@dataclass
class Removal:
    keys: set[str] = field(default_factory=set)
    anchors: set[str] = field(default_factory=set)
    destinations: set[str] = field(default_factory=set)
    dependents: dict[str, list[str]] = field(default_factory=dict)  # other message key -> anchors it links

    @property
    def empty(self) -> bool:
        return not (self.keys or self.anchors or self.destinations)


def plan_scope(plan: Any) -> tuple[set[str], set[str], set[str]]:
    steps = list(getattr(plan, "steps", []))
    send_keys = {s.key for s in steps if s.kind == "send"}
    dests = {s.destination for s in steps if s.destination}
    resources = {s.resource for s in steps if s.resource}
    return send_keys, dests, resources


def compute_removal(registry: dict[str, Any], plan: Any) -> Removal:
    send_keys, dests, resources = plan_scope(plan)
    keys = {k for k, v in registry.get("messages", {}).items()
            if k in send_keys or (isinstance(v, dict) and v.get("destination") in dests
                                  and v.get("resource") in resources)}
    anchors = {a for a, v in registry.get("anchors", {}).items()
               if isinstance(v, dict) and v.get("message_key") in keys}
    destinations = set()
    for dkey in registry.get("destinations", {}):
        base, _, res = dkey.partition("::")
        if base in dests and (not res or res in resources):
            destinations.add(dkey)
    dependents = {}
    for k, v in registry.get("messages", {}).items():
        if k in keys or not isinstance(v, dict):
            continue
        hits = sorted(set(v.get("references", [])) & anchors)
        if hits:
            dependents[k] = hits
    return Removal(keys, anchors, destinations, dependents)


def apply_removal(registry: dict[str, Any], removal: Removal) -> dict[str, Any]:
    """Remove the pass's records from a registry copy and return what was removed."""
    removed = {"messages": {}, "anchors": {}, "destinations": {}}
    for k in sorted(removal.keys):
        if k in registry["messages"]:
            removed["messages"][k] = registry["messages"].pop(k)
    for a in sorted(removal.anchors):
        if a in registry["anchors"]:
            removed["anchors"][a] = registry["anchors"].pop(a)
    for d in sorted(removal.destinations):
        if d in registry["destinations"]:
            removed["destinations"][d] = registry["destinations"].pop(d)
    return removed


# --------------------------------------------------------------------------------------
# Discord scan
# --------------------------------------------------------------------------------------
@dataclass
class Item:
    kind: str
    detail: str
    channel_id: str = ""
    message_id: str = ""
    thread_id: str = ""
    key: str = ""
    deletable: bool = False


@dataclass
class ScanReport:
    label: str
    guild_id: str
    removal: Removal
    plan_keys: set[str] = field(default_factory=set)
    same: list[Item] = field(default_factory=list)
    changed: list[Item] = field(default_factory=list)
    unknown: list[Item] = field(default_factory=list)
    missing: list[Item] = field(default_factory=list)
    foreign: list[Item] = field(default_factory=list)
    unreachable: list[Item] = field(default_factory=list)
    tracked_threads: list[Item] = field(default_factory=list)
    missing_threads: list[Item] = field(default_factory=list)
    orphan_mappings: list[Item] = field(default_factory=list)
    untracked_threads: list[Item] = field(default_factory=list)
    untracked_posts: list[Item] = field(default_factory=list)
    stale_anchors: list[str] = field(default_factory=list)
    old_jobs: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def url(self, channel_id: str, message_id: str = "") -> str:
        tail = f"/{message_id}" if message_id else ""
        return f"https://discord.com/channels/{self.guild_id}/{channel_id}{tail}"

    @property
    def problems(self) -> int:
        return (len(self.changed) + len(self.missing) + len(self.foreign) + len(self.unreachable)
                + len(self.missing_threads) + len(self.orphan_mappings) + len(self.stale_anchors))

    @property
    def needs_prompt(self) -> bool:
        return bool(not self.removal.empty or self.untracked_threads or self.untracked_posts or self.old_jobs)

    def delete_threads(self) -> list[Item]:
        return [i for i in self.tracked_threads + self.untracked_threads if i.deletable]

    def delete_messages(self) -> list[Item]:
        gone = {i.thread_id for i in self.delete_threads()}
        return [i for i in self.same + self.changed + self.unknown + self.untracked_posts
                if i.deletable and i.channel_id not in gone]

    def summary(self) -> str:
        r = self.removal
        lines = [f"**`{self.label}` has earlier posts or records.** Nothing has been posted or changed yet."]
        lines.append(f"Saved records for this pass: {len(r.keys)} messages, {len(r.destinations)} forum threads, {len(r.anchors)} section links.")
        if self.same or self.changed or self.unknown:
            lines.append(f"Still on Discord: {len(self.same)} unchanged, {len(self.changed)} with different text"
                         + (f", {len(self.unknown)} not compared" if self.unknown else "") + ".")
        bad = []
        if self.missing:
            bad.append(f"{len(self.missing)} saved posts were deleted")
        if self.missing_threads:
            bad.append(f"{len(self.missing_threads)} saved threads were deleted")
        if self.orphan_mappings:
            bad.append(f"{len(self.orphan_mappings)} forum threads saved with no starter post (the 'reconcile before resuming' error)")
        if self.foreign:
            bad.append(f"{len(self.foreign)} saved messages are not Rosy's")
        if self.unreachable:
            bad.append(f"{len(self.unreachable)} could not be checked")
        if self.stale_anchors:
            bad.append(f"{len(self.stale_anchors)} section links point to missing records")
        if bad:
            lines.append("Broken: " + "; ".join(bad) + ". A plain Continue will stop on these.")
        if self.untracked_threads or self.untracked_posts:
            lines.append(f"Old Rosy posts not in the records (likely from before a reset): "
                         f"{len(self.untracked_threads)} forum threads, {len(self.untracked_posts)} messages. "
                         "Continue or Overwrite would post a second copy next to them.")
        if self.old_jobs:
            lines.append(f"Unfinished earlier job(s) for this pass: {', '.join(self.old_jobs[:4])}. "
                         "Overwrite retires them; Continue starts a new job next to them.")
        if r.dependents:
            lines.append(f"{len(r.dependents)} messages from other passes link into this pass; "
                         "after an overwrite those links point at the old posts until that pass is redone.")
        n_threads, n_msgs = len(self.delete_threads()), len(self.delete_messages())
        lines.append("")
        lines.append("**Continue**: keep everything and publish as is.")
        lines.append("**Overwrite**: archive and clear this pass's records, then publish fresh copies. Old posts stay up.")
        lines.append(f"**Overwrite + delete**: same, and first delete Rosy's old posts for this pass "
                     f"({n_threads} threads, {n_msgs} messages). Asks again before deleting.")
        lines.append("Full list in the attached report. Buttons expire in 10 minutes.")
        return "\n".join(lines)

    def report_text(self) -> str:
        out = [f"Rosy pre-publish check for pass: {self.label}", f"Checked: {now_iso()}", ""]
        r = self.removal
        out.append(f"Saved records: {len(r.keys)} messages, {len(r.anchors)} section anchors, {len(r.destinations)} forum thread mappings")
        sections = [
            ("UNCHANGED (still posted, same text)", self.same),
            ("DIFFERENT TEXT (still posted; Continue would stop here)", self.changed),
            ("NOT COMPARED (still posted)", self.unknown),
            ("DELETED FROM DISCORD (record points at nothing)", self.missing),
            ("NOT ROSY'S MESSAGE", self.foreign),
            ("COULD NOT CHECK", self.unreachable),
            ("ROSY FORUM THREADS IN RECORDS", self.tracked_threads),
            ("SAVED FORUM THREADS THAT NO LONGER EXIST", self.missing_threads),
            ("THREAD MAPPING WITHOUT STARTER RECORD", self.orphan_mappings),
            ("OLD ROSY FORUM THREADS NOT IN RECORDS (same title as this pass)", self.untracked_threads),
            ("OLD ROSY MESSAGES NOT IN RECORDS (in this pass's channels/threads)", self.untracked_posts),
        ]
        for title, items in sections:
            if not items:
                continue
            out += ["", f"== {title}: {len(items)} =="]
            for i in items:
                link = self.url(i.thread_id or i.channel_id, i.message_id) if (i.channel_id or i.thread_id) else ""
                out.append(f"- {i.key or '-'} | {i.detail} | {link}")
        if self.stale_anchors:
            out += ["", f"== SECTION LINKS WITH MISSING RECORDS: {len(self.stale_anchors)} =="] + [f"- {a}" for a in self.stale_anchors]
        if r.dependents:
            out += ["", f"== OTHER-PASS MESSAGES LINKING INTO THIS PASS: {len(r.dependents)} =="]
            out += [f"- {k} -> {', '.join(v)}" for k, v in sorted(r.dependents.items())]
        if self.old_jobs:
            out += ["", "== UNFINISHED EARLIER JOBS FOR THIS PASS =="] + [f"- {j}" for j in self.old_jobs]
        if self.notes:
            out += ["", "== NOTES =="] + [f"- {n}" for n in self.notes]
        out += ["", f"Would delete on 'Overwrite + delete': {len(self.delete_threads())} threads, {len(self.delete_messages())} messages."]
        return "\n".join(out) + "\n"


def planned_thread_names(document: dict[str, Any], plan: Any) -> dict[str, set[str]]:
    """destination key -> forum thread titles this plan would create."""
    names: dict[str, set[str]] = {}
    resources = {r.get("id"): r for r in document.get("resources", []) if isinstance(r, dict)}
    for step in getattr(plan, "steps", []):
        if step.kind != "send" or not step.destination:
            continue
        dest = document.get("destinations", {}).get(step.destination, {})
        settings = dest.get("create_thread", {}) or {}
        if dest.get("forum_per_resource") or not settings.get("name"):
            name = (resources.get(step.resource) or {}).get("title", step.resource or "Documentation")
        else:
            name = settings["name"]
        name = re.sub(r"\s+", " ", str(name)).strip()[:100]
        if name:
            names.setdefault(step.destination, set()).add(name.casefold())
    return names


def _render(service: Any, document: dict[str, Any], step: Any, emoji_markup: dict[str, str]) -> str:
    rx = _rx()
    text = rx.render_tokens(step.content, service._url_map(), document.get("assets", {}),
                            document.get("external_links", {}),
                            manual=service.registry.get("manual_links", {}))
    return rx.render_custom_emojis(text, emoji_markup)


async def scan(service: Any, document: dict[str, Any], plan: Any, label: str,
               progress: Callable[[str], Awaitable[None]] | None = None) -> ScanReport:
    registry = service.registry
    removal = compute_removal(registry, plan)
    report = ScanReport(label=label, guild_id=str(service.guild_id), removal=removal,
                        plan_keys=plan_scope(plan)[0])
    client = service.client
    bot_id = getattr(getattr(client, "user", None), "id", None)
    steps = {s.key: s for s in plan.steps if s.kind == "send"}
    try:
        emoji_markup, _ = await service.resolve_custom_emojis(plan)
    except Exception:
        emoji_markup = {}

    async def say(text: str) -> None:
        if progress is not None:
            try:
                await progress(text)
            except Exception:
                pass

    # 1. Saved messages: are they still on Discord, and is the text the same?
    by_channel: dict[str, dict[int, str]] = {}
    for key in removal.keys:
        rec = registry["messages"].get(key) or {}
        try:
            by_channel.setdefault(str(rec["channel_id"]), {})[int(rec["message_id"])] = key
        except (KeyError, ValueError, TypeError):
            report.unreachable.append(Item("bad-record", "record has no channel/message id", key=key))
    checked = 0
    for channel_id, wanted in by_channel.items():
        found: dict[int, Any] = {}
        try:
            channel = await service.fetch_channel(int(channel_id))
        except discord.NotFound:
            for mid, key in wanted.items():
                report.missing.append(Item("missing", "channel/thread was deleted", channel_id, str(mid), key=key))
            continue
        except Exception as exc:
            for mid, key in wanted.items():
                report.unreachable.append(Item("unreachable", f"{type(exc).__name__}: {exc}"[:200], channel_id, str(mid), key=key))
            continue
        ids = sorted(wanted)
        scanned, cut = 0, False
        try:
            async for m in channel.history(limit=None, after=discord.Object(id=ids[0] - 1),
                                           before=discord.Object(id=ids[-1] + 1), oldest_first=True):
                scanned += 1
                if m.id in wanted:
                    found[m.id] = m
                if scanned > len(ids) + HISTORY_SLACK:
                    cut = True
                    break
        except discord.HTTPException:
            cut = True
        if cut:
            for mid in ids:
                if mid in found:
                    continue
                try:
                    found[mid] = await channel.fetch_message(mid)
                except discord.NotFound:
                    pass
                except discord.HTTPException as exc:
                    report.unreachable.append(Item("unreachable", f"{type(exc).__name__}: {exc}"[:200], channel_id, str(mid), key=wanted[mid]))
                    found[mid] = None
        for mid, key in wanted.items():
            m = found.get(mid, False)
            if m is None:
                continue  # already listed as unreachable
            if m is False:
                report.missing.append(Item("missing", "message was deleted", channel_id, str(mid), key=key))
                continue
            if bot_id is not None and m.author.id != bot_id:
                report.foreign.append(Item("foreign", f"author {m.author.id}", channel_id, str(mid), key=key))
                continue
            step = steps.get(key)
            if step is None:
                report.unknown.append(Item("posted", "not in this plan's steps", channel_id, str(mid), key=key, deletable=True))
                continue
            try:
                same = m.content == _render(service, document, step, emoji_markup)
            except Exception as exc:
                report.unknown.append(Item("posted", f"could not render: {exc}"[:200], channel_id, str(mid), key=key, deletable=True))
                continue
            (report.same if same else report.changed).append(
                Item("posted", "same text" if same else "different text", channel_id, str(mid), key=key, deletable=True))
        checked += len(wanted)
        await say(f"Checking earlier posts for `{label}`: {checked}/{len(removal.keys)} saved messages checked…")

    # 2. Saved forum threads and their starter records.
    record_channels = {str((registry["messages"].get(k) or {}).get("channel_id")) for k in removal.keys}
    tracked_ids: set[str] = set()
    for dkey in sorted(removal.destinations):
        d = registry["destinations"].get(dkey) or {}
        tid = str(d.get("thread_id", ""))
        tracked_ids.add(tid)
        try:
            thread = await service.fetch_channel(int(tid))
        except discord.NotFound:
            report.missing_threads.append(Item("thread-missing", f"{dkey} ({d.get('name', '')})", thread_id=tid, key=dkey))
            continue
        except Exception as exc:
            report.unreachable.append(Item("unreachable", f"{dkey}: {type(exc).__name__}: {exc}"[:200], thread_id=tid, key=dkey))
            continue
        owned = bot_id is not None and getattr(thread, "owner_id", None) == bot_id
        report.tracked_threads.append(Item("thread", f"{dkey}: {getattr(thread, 'name', '')}", thread_id=tid,
                                           channel_id=tid, key=dkey, deletable=owned))
        if tid not in record_channels:
            report.orphan_mappings.append(Item("orphan", f"{dkey}: thread saved, starter post not saved", thread_id=tid, key=dkey))
    report.stale_anchors = sorted(a for a, v in registry.get("anchors", {}).items()
                                  if isinstance(v, dict) and v.get("message_key") in steps
                                  and v.get("message_key") not in registry["messages"])

    for job in unfinished_jobs(report.plan_keys | removal.keys):
        report.old_jobs.append(f"{job['job_id']} ({job.get('status')})")

    # 3. Old Rosy posts/threads that the records no longer know about.
    await say(f"Checking `{label}` channels and forums for untracked old Rosy posts…")
    all_ids = {str(v.get("message_id")) for v in registry["messages"].values() if isinstance(v, dict)}
    all_threads = {str(v.get("thread_id")) for v in registry["destinations"].values() if isinstance(v, dict)}
    names = planned_thread_names(document, plan)
    guild = client.get_guild(service.guild_id) if hasattr(client, "get_guild") else None
    active_threads = None
    _, dests, _ = plan_scope(plan)
    for dest_key in sorted(dests):
        dest = document.get("destinations", {}).get(dest_key, {})
        kind = dest.get("type")
        target_id = dest.get("thread_id") or dest.get("channel_id") or dest.get("forum_id")
        if not target_id:
            continue
        try:
            target = await service.fetch_channel(int(target_id))
        except Exception as exc:
            report.notes.append(f"{dest_key}: could not open {target_id}: {type(exc).__name__}")
            continue
        if isinstance(target, discord.ForumChannel) and not dest.get("thread_id"):
            wanted_names = names.get(dest_key, set())
            if not wanted_names or bot_id is None:
                continue
            candidates = []
            try:
                if active_threads is None and guild is not None:
                    active_threads = await guild.active_threads()
                candidates += [t for t in (active_threads or []) if t.parent_id == target.id]
                async for t in target.archived_threads(limit=None):
                    candidates.append(t)
            except discord.HTTPException as exc:
                report.notes.append(f"{dest_key}: could not list forum threads: {exc}")
            seen = set()
            for t in candidates:
                if t.id in seen:
                    continue
                seen.add(t.id)
                if (str(t.id) not in all_threads and t.owner_id == bot_id
                        and re.sub(r"\s+", " ", t.name).strip().casefold() in wanted_names):
                    report.untracked_threads.append(Item("old-thread", f"{dest_key}: {t.name}", channel_id=str(t.id),
                                                         thread_id=str(t.id), deletable=True))
        elif hasattr(target, "history") and kind in ("channel", "thread", "auto", "forum"):
            try:
                async for m in target.history(limit=UNTRACKED_SCAN_LIMIT):
                    if m.author.id == bot_id and str(m.id) not in all_ids and m.id != getattr(target, "id", None):
                        preview = re.sub(r"\s+", " ", m.content or "(embed/attachment)")[:80]
                        report.untracked_posts.append(Item("old-post", f"{dest_key}: {preview}", str(target.id), str(m.id), deletable=True))
            except discord.HTTPException as exc:
                report.notes.append(f"{dest_key}: could not read history: {exc}")
    return report


def unfinished_jobs(keys: set[str]) -> list[dict[str, Any]]:
    rx = _rx()
    found = []
    for path in sorted(rx.JOBS.glob("*.json")):
        if path.name.endswith(".manifest.json"):
            continue
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if job.get("status") not in UNFINISHED or not job.get("job_id"):
            continue
        job_keys = {s.get("key") for s in job.get("plan_steps") or [] if isinstance(s, dict)}
        if job_keys & keys:
            found.append(job)
    return found


# --------------------------------------------------------------------------------------
# Overwrite (back up, optionally delete old posts, clear records)
# --------------------------------------------------------------------------------------
async def _delete_messages(service: Any, items: list[Item], say) -> tuple[int, list[str]]:
    rx = _rx()
    done, failures = 0, []
    by_channel: dict[str, list[Item]] = {}
    for i in items:
        by_channel.setdefault(i.channel_id, []).append(i)
    cutoff = datetime.now(timezone.utc) - timedelta(days=13, hours=12)
    for channel_id, group in by_channel.items():
        try:
            channel = await service.fetch_channel(int(channel_id))
        except discord.NotFound:
            done += len(group)
            continue
        except Exception as exc:
            failures += [f"{i.channel_id}/{i.message_id}: {exc}" for i in group]
            continue
        recent = [i for i in group if discord.utils.snowflake_time(int(i.message_id)) > cutoff]
        old = [i for i in group if i not in recent]
        for n in range(0, len(recent), 100):
            chunk = recent[n:n + 100]
            if len(chunk) == 1:
                old.append(chunk[0])
                continue
            try:
                await channel.delete_messages([discord.Object(id=int(i.message_id)) for i in chunk], reason=rx.REASON)
                done += len(chunk)
            except discord.HTTPException:
                old.extend(chunk)
        for i in old:
            try:
                await rx.send_with_rate_limit_retry(lambda i=i: channel.get_partial_message(int(i.message_id)).delete())
                done += 1
            except discord.NotFound:
                done += 1
            except discord.HTTPException as exc:
                failures.append(f"{i.channel_id}/{i.message_id}: {exc}")
            if done % 25 == 0:
                await say(f"Deleting old posts: {done}/{len(items)} messages…")
    return done, failures


async def overwrite(service: Any, report: ScanReport, *, delete: bool,
                    progress: Callable[[str], Awaitable[None]] | None = None) -> dict[str, Any]:
    rx = _rx()

    async def say(text: str) -> None:
        if progress is not None:
            try:
                await progress(text)
            except Exception:
                pass

    if service.resetting or (service.task is not None and not service.task.done()):
        raise rx.PublicationError("A publication or reset is running; pause it before overwriting")
    if service.lock.locked() or service.channels_lock.locked():
        raise rx.PublicationError("Publication or channel operations are busy; try again when they finish")
    async with service.lock:
        ledger = get_ledger(service)
        backup = rx.ROOT / "backups" / f"overwrite-{report.label[:40]}-{utc_stamp()}-{uuid4().hex[:6]}"
        backup.mkdir(parents=True, exist_ok=False)
        rx.write_json(backup / "published-links.json", service.registry)
        if ledger.path.exists():
            rx.write_json(backup / "posted-ledger.json", ledger.data)
        (backup / "pre-publish-check.txt").write_text(report.report_text(), encoding="utf-8")

        deleted_threads, deleted_messages, failures = 0, 0, []
        if delete:
            threads = report.delete_threads()
            for n, item in enumerate(threads, 1):
                try:
                    thread = await service.fetch_channel(int(item.thread_id))
                    if getattr(thread, "owner_id", None) != getattr(service.client.user, "id", None):
                        failures.append(f"thread {item.thread_id}: not created by Rosy, skipped")
                        continue
                    await rx.send_with_rate_limit_retry(lambda thread=thread: thread.delete(reason=rx.REASON))
                    deleted_threads += 1
                except discord.NotFound:
                    deleted_threads += 1
                except discord.HTTPException as exc:
                    failures.append(f"thread {item.thread_id}: {exc}")
                await say(f"Deleting old forum threads: {n}/{len(threads)}…")
            deleted_messages, more = await _delete_messages(service, report.delete_messages(), say)
            failures += more

        removed = apply_removal(service.registry, report.removal)
        service.persist_registry()
        ledger_removed = ledger.remove_keys(report.removal.keys)
        superseded = []
        for job in unfinished_jobs(report.removal.keys | report.plan_keys):
            rx.write_json(backup / f"job-{job['job_id']}.json", job)
            job["status"] = "superseded"
            job["error"] = f"Superseded by an overwrite of {report.label} at {now_iso()} (backup {backup.name})"
            service.save_job(job)
            superseded.append(job["job_id"])
        archive = {"format": "rosy-overwritten-pass-v1", "pass": report.label, "overwritten_utc": now_iso(),
                   "deleted_old_posts": delete, "deleted_threads": deleted_threads,
                   "deleted_messages": deleted_messages, "delete_failures": failures,
                   "superseded_jobs": superseded, "removed_registry_records": removed,
                   "removed_ledger_records": ledger_removed}
        archive_path = backup / f"overwritten-{report.label[:60]}.json"
        rx.write_json(archive_path, archive)
        LOGGER.warning("Overwrote publication records for %s (delete=%s); backup %s", report.label, delete, backup)
        return {"backup": str(backup), "archive": archive_path, "removed": {k: len(v) for k, v in removed.items()},
                "deleted_threads": deleted_threads, "deleted_messages": deleted_messages,
                "failures": failures, "superseded": superseded}


# --------------------------------------------------------------------------------------
# Discord UI
# --------------------------------------------------------------------------------------
class ChoiceView(discord.ui.View):
    def __init__(self, user_id: int, n_threads: int, n_messages: int):
        super().__init__(timeout=VIEW_TIMEOUT)
        self.user_id = user_id
        self.choice: str | None = None
        self.n_threads, self.n_messages = n_threads, n_messages
        self._main()

    def _button(self, label: str, style: discord.ButtonStyle, value: str, disabled: bool = False):
        button = discord.ui.Button(label=label, style=style, disabled=disabled)

        async def callback(interaction: discord.Interaction, value=value):
            if value == "ask-delete":
                self._confirm()
                await interaction.response.edit_message(
                    content=(f"**Delete Rosy's old posts for this pass?** This deletes {self.n_threads} forum threads "
                             f"and {self.n_messages} messages and cannot be undone. A backup of the records and a "
                             "link export are saved first; the posts themselves cannot be restored."),
                    view=self)
                return
            if value == "back":
                self._main()
                await interaction.response.edit_message(view=self)
                return
            self.choice = value
            for item in self.children:
                item.disabled = True
            await interaction.response.edit_message(view=self)
            self.stop()

        button.callback = callback
        self.add_item(button)

    def _main(self) -> None:
        self.clear_items()
        self._button("Continue", discord.ButtonStyle.secondary, "continue")
        self._button("Overwrite", discord.ButtonStyle.primary, "overwrite")
        self._button("Overwrite + delete old posts", discord.ButtonStyle.danger, "ask-delete",
                     disabled=not (self.n_threads or self.n_messages))
        self._button("Cancel", discord.ButtonStyle.secondary, "cancel")

    def _confirm(self) -> None:
        self.clear_items()
        self._button(f"Yes, delete {self.n_threads} threads + {self.n_messages} messages", discord.ButtonStyle.danger, "delete")
        self._button("Back", discord.ButtonStyle.secondary, "back")
        self._button("Cancel", discord.ButtonStyle.secondary, "cancel")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("Only the person who ran /publish can answer this.", ephemeral=True)
            return False
        return True


async def _edit(interaction: discord.Interaction, **kwargs) -> None:
    try:
        await interaction.edit_original_response(**kwargs)
    except discord.HTTPException as exc:
        LOGGER.warning("Could not update the /publish response: %s", exc)


async def confirm_publish(service: Any, interaction: discord.Interaction, document: dict[str, Any],
                          plan: Any, *, file_name: str = "", channel: str = "", phase: str = "all") -> bool:
    """Run from /publish before the job is created. True = go ahead, False = stop."""
    rx = _rx()
    label = pass_label(document, file_name)
    ledger = get_ledger(service)

    async def progress(text: str) -> None:
        await _edit(interaction, content=rx.discord_clip(text))

    await progress(f"Checking `{label}` for earlier posts before publishing…")
    report = await scan(service, document, plan, label, progress=progress)
    if not report.needs_prompt:
        ledger.claim(label, file_name, plan)
        return True
    folder = rx.ROOT / "prepublish-checks"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"check-{label[:60]}-{utc_stamp()}.txt"
    path.write_text(report.report_text(), encoding="utf-8")
    view = ChoiceView(interaction.user.id, len(report.delete_threads()), len(report.delete_messages()))
    try:
        await interaction.edit_original_response(content=rx.discord_clip(report.summary(), 1990),
                                                 attachments=[discord.File(path, filename=path.name)], view=view)
    except discord.HTTPException:
        await interaction.edit_original_response(content=rx.discord_clip(report.summary() + f"\nReport saved on the VPS: `{path}`", 1990), view=view)
    await view.wait()
    choice = view.choice
    if choice in (None, "cancel"):
        await _edit(interaction, content=("Publish cancelled. Nothing was posted, changed or deleted."
                                          if choice else "No answer within 10 minutes, so nothing was published. Run /publish again when ready."),
                    view=None)
        return False
    if choice == "continue":
        ledger.claim(label, file_name, plan)
        await progress(f"Continuing `{label}` with its existing records…")
        return True
    result = await overwrite(service, report, delete=(choice == "delete"), progress=progress)
    ledger.claim(label, file_name, plan)
    text = (f"**Overwrite done for `{label}`.** Cleared {result['removed']['messages']} message records, "
            f"{result['removed']['destinations']} thread records and {result['removed']['anchors']} section links.")
    if choice == "delete":
        text += f" Deleted {result['deleted_threads']} old threads and {result['deleted_messages']} old messages."
    if result["failures"]:
        text += f" {len(result['failures'])} deletions failed (listed in the archive file)."
    if result["superseded"]:
        text += f" Retired old jobs: {', '.join(result['superseded'])}."
    text += f"\nBackup: `{result['backup']}`. Publishing now…"
    files = [discord.File(path, filename=path.name), discord.File(result["archive"], filename=Path(result["archive"]).name)]
    try:
        await interaction.edit_original_response(content=rx.discord_clip(text, 1990), attachments=files, view=None)
    except discord.HTTPException:
        await _edit(interaction, content=rx.discord_clip(text, 1990), view=None)
    return True


# --------------------------------------------------------------------------------------
# Install: wrap the service and add /publish_export
# --------------------------------------------------------------------------------------
def install(client: discord.Client, guild_id: int, service: Any) -> None:
    rx = _rx()
    if getattr(service, "_rosy_publish_safety", False):
        return
    service._rosy_publish_safety = True
    ledger = get_ledger(service)

    original_record = service._record_message

    def record_message(step, message, content):
        original_record(step, message, content)
        try:
            get_ledger(service).record(step, message)
        except Exception:
            LOGGER.exception("Could not write posted-ledger entry for %s", getattr(step, "key", "?"))

    service._record_message = record_message

    original_make_job = service.make_job

    def make_job(document, plan, **kwargs):
        job = original_make_job(document, plan, **kwargs)
        try:
            lg = get_ledger(service)
            labels = {lg.pass_for(s.key, s.destination) for s in plan.steps if s.kind == "send"}
            for label in labels - {"unassigned"}:
                lg.note_job(label, job["job_id"])
        except Exception:
            LOGGER.exception("Could not note job in posted ledger")
        return job

    service.make_job = make_job

    original_reset = service.reset_publication_state

    async def reset_publication_state():
        result = await original_reset()
        try:
            lg = get_ledger(service)
            if lg.path.exists():
                lg.path.replace(Path(result["backup"]) / lg.path.name)
            _LEDGERS.pop(id(service), None)
            get_ledger(service).save()
            result["ledger_archived"] = True
        except Exception:
            LOGGER.exception("Could not archive the posted ledger during reset")
        return result

    service.reset_publication_state = reset_publication_state

    scope = discord.Object(id=int(guild_id))
    tree = client.tree

    async def pass_autocomplete(interaction: discord.Interaction, current: str):
        labels = sorted(get_ledger(service).data["passes"])
        return [app_commands.Choice(name=l[:100], value=l[:100]) for l in labels if current.lower() in l][:25]

    @tree.command(name="publish_export", description="Download every message link Rosy posted, by pass (JSON + CSV).", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(pass_name="Blank = all passes")
    @app_commands.autocomplete(pass_name=pass_autocomplete)
    async def publish_export(interaction: discord.Interaction, pass_name: str = ""):
        if rx.ensure_ownership(interaction, int(guild_id)) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            lg = get_ledger(service)
            lg.backfill(service.registry)
            if pass_name and pass_name not in lg.data["passes"]:
                raise rx.PublicationError(f"No saved pass named {pass_name}")
            data = lg.export(pass_name, service.registry)
            folder = rx.ROOT / "exports"
            folder.mkdir(parents=True, exist_ok=True)
            stem = f"rosy-posted-links-{(pass_name or 'all-passes')[:60]}-{utc_stamp()}"
            jpath, cpath = folder / f"{stem}.json", folder / f"{stem}.csv"
            rx.write_json(jpath, data)
            cpath.write_text(Ledger.export_csv(data), encoding="utf-8")
            total = sum(p["message_count"] for p in data["passes"])
            text = (f"Posted-link export: {len(data['passes'])} pass(es), {total} messages. "
                    "JSON has per-document link lists and forum threads; CSV opens in Sheets.")
            try:
                await interaction.edit_original_response(content=text, attachments=[
                    discord.File(jpath, filename=jpath.name), discord.File(cpath, filename=cpath.name)])
            except discord.HTTPException:
                await interaction.edit_original_response(content=f"{text}\nSaved on the VPS: `{jpath}` and `{cpath}`")
        except Exception as exc:
            LOGGER.exception("Posted-link export failed")
            await interaction.edit_original_response(content=f"Export failed: {rx.short_error(exc)}")

    LOGGER.info("Publish safety installed: ledger %s (%d passes)", ledger.path, len(ledger.data["passes"]))


# --------------------------------------------------------------------------------------
# Auto-bind: find the YAGPDB message posted at a checkpoint instead of /publish_bind
# --------------------------------------------------------------------------------------
AUTO_BIND_LOOKAHEAD = 25


def missing_bindings(service: Any, job: dict[str, Any]) -> list[str]:
    return [key for key in job.get("required_bindings", [])
            if key not in job.get("manual_links", {})
            or job["manual_links"][key] != service.registry["manual_links"].get(key)]


async def find_checkpoint_message(service: Any, job: dict[str, Any]) -> Any | None:
    """The single bot message (e.g. YAGPDB) posted after Rosy's last post in the
    paused document's channel. None when there is no clear single answer."""
    if job.get("status") != "paused":
        return None
    cursor = int(job.get("cursor", 0))
    steps = job.get("plan_steps") or []
    if not 0 < cursor <= len(steps) or (steps[cursor - 1] or {}).get("kind") != "pause":
        return None
    resource = steps[cursor - 1].get("resource")
    own = [r for r in service.registry["messages"].values()
           if isinstance(r, dict) and r.get("resource") == resource and r.get("message_id") and r.get("channel_id")]
    if not own:
        return None
    channel_id = max(own, key=lambda r: int(r["message_id"]))["channel_id"]
    last_id = max(int(r["message_id"]) for r in service.registry["messages"].values()
                  if isinstance(r, dict) and str(r.get("channel_id")) == str(channel_id) and r.get("message_id"))
    channel = await service.fetch_channel(int(channel_id))
    bot_id = getattr(getattr(service.client, "user", None), "id", None)
    later = [m async for m in channel.history(limit=AUTO_BIND_LOOKAHEAD, after=discord.Object(id=last_id),
                                               oldest_first=True)]
    if any(m.author.id == bot_id for m in later):
        return None  # Rosy posted after its last record; not a clean checkpoint
    candidates = [m for m in later if getattr(m.author, "bot", False)]
    return candidates[0] if len(candidates) == 1 else None


async def auto_bind(service: Any, job: dict[str, Any], timeout: float = 2.0) -> dict[str, Any]:
    """Called by /publish_resume. Binds the checkpoint's one required link to the
    YAGPDB message posted there; otherwise leaves the job for /publish_bind."""
    keys = missing_bindings(service, job)
    if len(keys) != 1:
        return job
    try:
        message = await asyncio.wait_for(find_checkpoint_message(service, job), timeout)
        if message is None:
            return job
        await asyncio.wait_for(service.bind_manual_link(job, keys[0], message.jump_url), timeout)
    except (asyncio.TimeoutError, discord.HTTPException, ValueError) as exc:
        LOGGER.warning("Auto-bind for %s skipped: %s", keys[0], exc)
        return job
    LOGGER.info("Auto-bound %s to %s for job %s", keys[0], message.jump_url, job.get("job_id"))
    return service.load_job(job["job_id"])
