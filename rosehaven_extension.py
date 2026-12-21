"""Attach JSON-driven channel management and resumable publishing to an existing discord.py bot.

Integration (after the existing `client = ExportClient()` line):
    from rosehaven_extension import register_rosehaven
    register_rosehaven(client, GUILD_ID)

Place rosehaven_core.py alongside this module. Requires discord.py >= 2.6.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4
from urllib.parse import urlsplit

import discord
from discord import app_commands

from rosehaven_core import (
    PublicationError, Plan, Step, compile_plan, fingerprint, render_tokens,
    snowflake, utf16_length, validate_destinations, select_plan, selected_destinations,
    custom_emoji_names, render_custom_emojis, TEMPLATE, redo_registry, build_redo_continuation,
    build_footer_repair, footer_order_issues, refresh_unsent_index_pages,
    apply_publication_mode, build_restart_continuation, build_rebuild_continuation, restart_binding_keys, PUBLICATION_MODES,
)

LOGGER = logging.getLogger("rosehaven-publisher")
ROOT = Path(os.getenv("ROSEHAVEN_PUBLICATION_DIRECTORY", "publication_state")).resolve()
ROOT.mkdir(parents=True, exist_ok=True)
JOBS = ROOT / "jobs"
JOBS.mkdir(exist_ok=True)
REGISTRY_PATH = ROOT / "published-links.json"
REDO_JOURNAL = ROOT / "redo-transaction.json"
MAX_JSON_BYTES = max(512 * 1024, int(os.getenv("ROSEHAVEN_MAX_JSON_BYTES", str(12 * 1024 * 1024))))
REASON = "Rosehaven JSON documentation publisher"
MESSAGE_URL = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord\.com/channels/(\d+)/(\d+)/(\d+)(?:/)?$")


def hero_image_matches(message: Any, expected: str) -> bool:
    """Discord may refresh signed query parameters or switch CDN hostnames.

    Match the exact attachment path only for Discord's two attachment hosts;
    other image providers still require exact URLs. No unrelated image counts
    as a match. A suppressed embed is not considered present for this check.
    """
    if getattr(getattr(message, "flags", None), "suppress_embeds", False):
        return False
    def attachment_path(url):
        if not isinstance(url, str):
            return None
        try:
            p = urlsplit(url)
        except ValueError:
            return None
        if (p.scheme == "https" and p.netloc.lower() in
                {"cdn.discordapp.com", "media.discordapp.net"} and
                re.fullmatch(r"/attachments/[0-9]+/[0-9]+/[^/]+", p.path)):
            return p.path
        return None
    expected_path = attachment_path(expected)
    for embed in getattr(message, "embeds", []):
        actual = getattr(getattr(embed, "image", None), "url", None)
        if actual == expected or (expected_path is not None and attachment_path(actual) == expected_path):
            return True
    return False


async def send_with_rate_limit_retry(operation, *, attempts: int = 5):
    """discord.py handles ordinary bucket throttling. Retry only explicit 429
    rejection (or its pre-request RateLimited exception), never an uncertain
    network error/5xx that might have created a duplicate. Pending state stays
    durable until the send is confirmed."""
    for attempt in range(attempts):
        try:
            return await operation()
        except Exception as exc:
            is_429 = isinstance(exc, discord.HTTPException) and getattr(exc, "status", None) == 429
            rate_type = getattr(discord, "RateLimited", None)
            if not (is_429 or isinstance(rate_type, type) and isinstance(exc, rate_type)) or attempt + 1 == attempts:
                raise
            response = getattr(exc, "response", None)
            headers = getattr(response, "headers", {}) or {}
            retry = getattr(exc, "retry_after", None) or headers.get("Retry-After") or headers.get("X-RateLimit-Reset-After")
            try:
                wait = max(0.5, float(retry)) if retry is not None else max(2.0, 2.0 ** attempt)
            except (TypeError, ValueError):
                wait = max(2.0, 2.0 ** attempt)
            if not 0 <= wait <= 3600:
                raise
            LOGGER.warning("Discord rate limited publication; retrying rejected request after %.2fs", wait + 0.25)
            await asyncio.sleep(wait + 0.25)


def parse_message_url(url: str, guild_id: int) -> tuple[int, int]:
    match = MESSAGE_URL.fullmatch(url.strip()) if isinstance(url, str) else None
    if not match or int(match.group(1)) != guild_id:
        raise PublicationError("Expected a complete Discord message URL belonging to this server")
    return int(match.group(2)), int(match.group(3))


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_json(path: Path, data: Any) -> None:
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    with temp.open("w", encoding="utf-8") as out:
        json.dump(data, out, indent=2, ensure_ascii=False)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)


def read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise PublicationError("JSON root must be an object")
    return data


def ensure_ownership(interaction: discord.Interaction, guild_id: int) -> discord.Guild | None:
    if interaction.guild_id != guild_id or not isinstance(interaction.guild, discord.Guild):
        return None
    if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
        return None
    return interaction.guild


async def attachment_json(file: discord.Attachment) -> dict[str, Any]:
    if not file.filename.lower().endswith(".json"):
        raise PublicationError("Upload an unzipped .json file")
    if file.size > MAX_JSON_BYTES:
        raise PublicationError(f"JSON exceeds configured {MAX_JSON_BYTES:,} byte limit")
    data = await file.read()
    if len(data) > MAX_JSON_BYTES:
        raise PublicationError("JSON file too large")
    try:
        parsed = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PublicationError(f"Invalid UTF-8 JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise PublicationError("JSON root must be an object")
    return parsed


async def send_file_or_path(interaction: discord.Interaction, text: str, path: Path) -> None:
    # Slash interactions may expire during long jobs; reports remain on disk regardless.
    try:
        await interaction.edit_original_response(content=text[:1900],
                                                 attachments=[discord.File(path, filename=path.name)])
    except discord.HTTPException:
        await interaction.edit_original_response(content=f"{text[:1500]}\nSaved locally: `{path}`")


async def acknowledge_resume_silently(interaction: discord.Interaction) -> None:
    """Slash commands must be acknowledged. Defer, then immediately remove
    the deferred response instead of sending a visible confirmation."""
    try:
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.delete_original_response()
    except discord.NotFound:
        pass  # response already absent / expired
    except discord.HTTPException as exc:
        LOGGER.warning("Could not clear deferred resume acknowledgement: %s", exc)


def discord_clip(text: str, limit: int = 1850) -> str:
    """Clip to Discord's UTF-16 length limit, not Python code point length."""
    if utf16_length(text) <= limit:
        return text
    length = 0
    parts: list[str] = []
    for char in text:
        units = 2 if ord(char) > 0xffff else 1
        if length + units > limit - 3:
            break
        parts.append(char)
        length += units
    return "".join(parts) + "..."


def short_error(exc: Exception, limit: int = 1550) -> str:
    """A Discord interaction response must stay below Discord's 2,000-char cap."""
    raw = f"{type(exc).__name__}: {exc}"
    return discord_clip(raw, limit)


def format_stop_step(step: Step | None) -> str:
    if step is None:
        return "Preflight/startup (no publication step reached)"
    parts = [f"`{step.resource or 'master'}`", f"`{step.key}`"]
    if step.destination:
        parts.append(f"destination `{step.destination}`")
    return " / ".join(parts)


def notification_message(job: dict[str, Any], kind: str, step: Step | None = None,
                         last_link: str = "") -> str:
    """Create compact, actionable, non-ephemeral notices for the invoking admin."""
    user_id = str(job.get("notify_user_id") or "")
    ping = f"<@{user_id}> " if user_id.isdigit() else ""
    titles = {"checkpoint": "Publication paused — YAGPDB checkpoint",
              "paused": "Publication paused",
              "blocked": "Publication blocked",
              "error": "Publication failed",
              "completed": "Publication completed"}
    title = titles.get(kind, "Publication update")
    lines = [f"{ping}**{title}**", 
             f"Step **{job.get('cursor', 0)}/{job.get('step_count', '?')}** | "
             f"{format_stop_step(step)}",
             f"Job: `{job['job_id']}`"]
    if last_link:
        lines.append(f"Last published message: {last_link}")
    if kind in ("checkpoint", "paused"):
        lines.append(f"Reason: {str(job.get('pause_reason') or 'Paused')[:520]}")
        required = job.get('required_bindings', [])
        if required:
            lines.append("Required YAGPDB link key(s): " + ", ".join(f"`{x}`" for x in required))
            lines.append("Next: complete the YAGPDB step, run `/publish_bind` with its message URL "
                         "(key and job ID optional when unambiguous), then `/publish_resume`.")
        else:
            lines.append("Next: use `/publish_resume` when ready.")
    elif kind in ("error", "blocked"):
        lines.append(f"Error: {str(job.get('error') or 'Unknown error')[:780]}")
        lines.append("Next: inspect the error and run `/publish_status` (or `/publish_reconcile` "
                     "for an uncertain send). Do not restart `/publish`.")
    elif kind == "completed":
        lines.append(f"Messages created: {job.get('success_count', 0)}; "
                     f"unchanged: {job.get('unchanged_count', 0)}.")
    lines.append("You can omit `job_id` in `/publish_status`, `/publish_bind`, and `/publish_resume` "
                 "when only one eligible job exists.")
    body = "\n".join(lines)
    return discord_clip(body, 1850)



def progress_completion_points(plan: Plan, phase: str) -> dict[str, tuple[int, set[str]]]:
    """Return the final work-step cursor and send keys for each complete document.

    Ignore generated entry/completion pauses. A document is only complete when
    all of its scheduled messages and real manual checkpoints are behind the
    durable cursor. Content/navigation-only runs are not whole documents.
    """
    if phase not in ("all", "master"):
        return {}
    points: dict[str, int] = {}
    keys: dict[str, set[str]] = {}
    for index, step in enumerate(plan.steps, 1):
        if not step.resource:
            continue
        if step.kind == "pause" and step.key.startswith(("channel-boundary-", "yagpdb-entry-")):
            continue
        points[step.resource] = index
        if step.kind == "send":
            keys.setdefault(step.resource, set()).add(step.key)
    return {rid: (point, keys[rid]) for rid, point in sorted(points.items(), key=lambda x: x[1])
            if rid in keys}

def strip_channel(label: str) -> str:
    return label if len(label) < 100 else label[:97] + "..."


class PublicationService:
    def __init__(self, client: discord.Client, guild_id: int):
        self.client = client
        self.guild_id = guild_id
        self.lock = asyncio.Lock()
        self.channels_lock = asyncio.Lock()
        self.task: asyncio.Task | None = None
        self.pause_flag = False
        self.active_job_id: str | None = None
        self.resetting = False
        self.recover_redo_transaction()
        self.registry = self.load_registry()

    def recover_redo_transaction(self) -> None:
        """Rollback a local redo transaction interrupted before any Discord sends."""
        if not REDO_JOURNAL.exists():
            return
        journal = read_json(REDO_JOURNAL)
        backup = Path(journal["backup"])
        write_json(REGISTRY_PATH, read_json(backup / "published-links.json"))
        old = read_json(backup / "original-job.json")
        write_json(self.job_path(old["job_id"]), old)
        for other_id in journal.get("other_jobs", []):
            write_json(self.job_path(other_id), read_json(backup / f"job-{other_id}.json"))
        new_id = journal["new_job_id"]
        self.job_path(new_id).unlink(missing_ok=True)
        self.manifest_path(new_id).unlink(missing_ok=True)
        REDO_JOURNAL.unlink()
        LOGGER.warning("Recovered interrupted local redo; backup at %s", backup)

    def load_registry(self) -> dict[str, Any]:
        if not REGISTRY_PATH.exists():
            return {"schema_version": 1, "guild_id": str(self.guild_id),
                    "messages": {}, "anchors": {}, "destinations": {}, "manual_links": {}}
        value = read_json(REGISTRY_PATH)
        if str(value.get("guild_id")) != str(self.guild_id):
            raise PublicationError("The registry file belongs to a different guild. Check ROSEHAVEN_PUBLICATION_DIRECTORY.")
        value.setdefault("manual_links", {})
        for section in ("messages", "anchors", "destinations", "manual_links"):
            if not isinstance(value.get(section), dict):
                raise PublicationError(f"Corrupt publication registry: {section}")
        return value

    def persist_registry(self) -> None:
        write_json(REGISTRY_PATH, self.registry)

    def job_path(self, job_id: str) -> Path:
        if not job_id or len(job_id) != 16 or not all(c in "0123456789abcdef" for c in job_id):
            raise PublicationError("Job ID must be a 16-character hexadecimal ID")
        return JOBS / f"{job_id}.json"

    def manifest_path(self, job_id: str) -> Path:
        self.job_path(job_id)  # validate before constructing a file name
        return JOBS / f"{job_id}.manifest.json"

    def load_job(self, job_id: str) -> dict[str, Any]:
        path = self.job_path(job_id)
        if not path.exists():
            raise PublicationError(f"Unknown publication job: {job_id}")
        return read_json(path)

    def save_job(self, job: dict[str, Any]) -> None:
        job["updated_utc"] = timestamp()
        write_json(self.job_path(job["job_id"]), job)

    def find_job(self, job_id: str, requester_id: int, *,
                 allowed_statuses: set[str] | None = None,
                 latest_if_many: bool = False) -> dict[str, Any]:
        """Recover a job after bot restart without pasting a 16-character ID.

        Prefer jobs initiated by this admin. Do not silently resume or bind the
        wrong job if several unfinished publications exist.
        """
        if job_id.strip():
            return self.load_job(job_id.strip())
        candidates: list[dict[str, Any]] = []
        for path in JOBS.glob("*.json"):
            if path.name.endswith(".manifest.json"):
                continue
            try:
                job = read_json(path)
                jid = job.get("job_id", "")
                if str(job.get("guild_id")) != str(self.guild_id):
                    continue
                if path != self.job_path(jid) or not self.manifest_path(jid).exists():
                    continue
                if allowed_statuses is not None and job.get("status") not in allowed_statuses:
                    continue
                owner = str(job.get("notify_user_id") or "")
                if owner and owner != str(requester_id):
                    continue
                candidates.append(job)
            except (ValueError, OSError, json.JSONDecodeError, PublicationError):
                LOGGER.warning("Skipping unreadable job record %s", path.name)
        if not candidates:
            raise PublicationError("No matching publication job found. Run /publish first, "
                                   "or provide job_id for another administrator's job.")
        candidates.sort(key=lambda j: (j.get("updated_utc", ""),
                                       j.get("created_utc", ""), j["job_id"]), reverse=True)
        if len(candidates) > 1 and not latest_if_many:
            ids = ", ".join(j["job_id"] for j in candidates[:4])
            raise PublicationError(f"Multiple unfinished publication jobs exist ({ids}); "
                                   "provide job_id to choose safely.")
        return candidates[0]

    async def reset_publication_state(self) -> dict[str, Any]:
        """Back up and clear publication jobs/links without touching Discord or channel-ops.

        Only the registry and publication jobs are moved. In particular,
        executed-channel-operations.json is preserved to prevent accidental
        replay of destructive channel management actions. The backup stays in
        publication_state/backups and can be restored manually if needed.
        """
        if self.resetting:
            raise PublicationError("A publication-state reset is already in progress")
        self.resetting = True
        try:
            if self.task is not None and not self.task.done():
                raise PublicationError(
                    "A publication is running. Use /publish_pause and wait for it "
                    "to finish pausing before resetting state.")
            if self.lock.locked() or self.channels_lock.locked():
                raise PublicationError(
                    "Publication or channel operations are still in progress. Try again after they finish.")
            async with self.lock:
                if self.task is not None and not self.task.done():
                    raise PublicationError("A publication started during reset; no records were changed")

                # No awaits between the first file move and completion: other
                # slash-command handlers cannot access a half-reset registry.
                message_count = len(self.registry.get("messages", {}))
                anchor_count = len(self.registry.get("anchors", {}))
                job_count = sum(1 for p in JOBS.glob("*.json")
                                if not p.name.endswith(".manifest.json"))
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                backup_dir = ROOT / "backups" / f"publication-reset-{stamp}-{uuid4().hex[:8]}"
                backup_dir.mkdir(parents=True, exist_ok=False)
                moved_registry = False
                moved_jobs = False
                try:
                    if REGISTRY_PATH.exists():
                        REGISTRY_PATH.replace(backup_dir / REGISTRY_PATH.name)
                        moved_registry = True
                    if JOBS.exists():
                        JOBS.replace(backup_dir / "jobs")
                        moved_jobs = True
                    JOBS.mkdir(parents=True, exist_ok=True)
                    self.registry = self.load_registry()
                    self.persist_registry()
                except Exception as exc:
                    # Roll back the file operations if any part of the reset
                    # failed. Preserve the original backup if rollback fails.
                    try:
                        if moved_registry and REGISTRY_PATH.exists():
                            REGISTRY_PATH.unlink()
                        if moved_jobs:
                            if JOBS.exists():
                                if any(JOBS.iterdir()):
                                    raise PublicationError(
                                        "Reset rollback found new job records; manual recovery needed")
                                JOBS.rmdir()
                            (backup_dir / "jobs").replace(JOBS)
                        if moved_registry:
                            (backup_dir / REGISTRY_PATH.name).replace(REGISTRY_PATH)
                        self.registry = self.load_registry()
                    except Exception as rollback_exc:
                        LOGGER.exception("Publication-state reset rollback failed; backup at %s", backup_dir)
                        raise PublicationError(
                            f"Reset failed and rollback could not finish. Files are in {backup_dir}; "
                            "stop the bot and restore them manually before publishing.") from rollback_exc
                    raise PublicationError(f"Reset aborted; original publication records restored: {exc}") from exc

                self.pause_flag = False
                self.active_job_id = None
                LOGGER.warning("Publication state reset for guild %s; backed up to %s",
                               self.guild_id, backup_dir)
                return {"backup": str(backup_dir), "messages": message_count,
                        "anchors": anchor_count, "jobs": job_count}
        finally:
            self.resetting = False

    def last_published_link(self, step: Step | None) -> str:
        if step is None or not step.resource:
            return ""
        # Dict insertion order tracks publication order, including after restart.
        for record in reversed(list(self.registry["messages"].values())):
            if record.get("resource") == step.resource and record.get("url"):
                return record["url"]
        return ""

    def forum_yagpdb_pause(self, job: dict[str, Any], document: dict[str, Any] | None = None,
                          plan: Plan | None = None) -> Step | None:
        """Identify a consumed YAGPDB pause in a forum resource, not a manual
        administrator pause, error, or fixed-channel checkpoint. No network IO."""
        if job.get("status") != "paused" or str(job.get("guild_id")) != str(self.guild_id):
            return None
        cursor = int(job.get("cursor", 0))
        steps = plan.steps if plan is not None else job.get("plan_steps", [])
        if not 0 < cursor <= len(steps):
            return None
        raw = steps[cursor - 1]
        step = raw if isinstance(raw, Step) else Step(**raw)
        if (step.kind != "pause" or not step.destination or
                not (step.key.startswith("yagpdb-entry-") or ".yagpdb-" in step.key) or
                (job.get("current_step") or {}).get("key") != step.key or
                job.get("pause_reason") != step.notice):
            return None
        if document is None:
            document = read_json(self.manifest_path(job["job_id"]))
            if fingerprint(document) != job.get("manifest_sha256"):
                raise PublicationError("Saved publication JSON changed; refusing to resume")
        dest = document.get("destinations", {}).get(step.destination, {})
        if dest.get("type") == "forum":
            return step
        if dest.get("type") not in ("auto", "thread"):
            return None
        map_key = step.destination + (f"::{step.resource}" if dest.get("forum_per_resource") else "")
        mapping = self.registry["destinations"].get(map_key, {})
        parent = dest.get("forum_id") or dest.get("channel_id")
        if mapping.get("thread_id") and str(mapping.get("forum_id")) == str(parent):
            return step
        channel_id = dest.get("thread_id") or dest.get("channel_id")
        channel = self.client.get_channel(int(channel_id)) if channel_id else None
        if isinstance(channel, discord.ForumChannel) or (
                isinstance(channel, discord.Thread) and isinstance(channel.parent, discord.ForumChannel)):
            return step
        return None

    def notice_channel_id(self, job: dict[str, Any], kind: str, step: Step | None) -> Any:
        # Keep the existing notification routing. Entry gates ping the original
        # command channel; actual checkpoints ping the resource's thread.
        channel_id = job.get("notify_channel_id")
        if kind == "checkpoint" and step and not step.key.startswith("channel-boundary-"):
            link = self.last_published_link(step)
            if link:
                channel_id = link.rstrip("/").split("/")[-2]
        return channel_id

    def remember_checkpoint_notice(self, job: dict[str, Any], step: Step | None,
                                   sent: Any, content: str) -> None:
        """Persist the exact public notice, separately from published content."""
        if step is None or self.forum_yagpdb_pause(job) is None:
            return
        job["checkpoint_notice"] = {
            "step_key": step.key, "cursor": job["cursor"],
            "channel_id": str(sent.channel.id), "message_id": str(sent.id),
            "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        }
        self.save_job(job)

    async def cleanup_checkpoint_notice(self, job: dict[str, Any], step: Step) -> None:
        """Remove only this checkpoint's verified bot-authored ping. A legacy
        job may recover one exact notice in the expected channel's last 100
        messages. Missing, inaccessible, or ambiguous notices are left alone.
        Cleanup is best effort and never prevents publication from continuing."""
        try:
            kind = "paused" if step.key.startswith("yagpdb-entry-") else "checkpoint"
            expected = notification_message(job, kind, step, last_link=self.last_published_link(step))
            record = job.get("checkpoint_notice")
            recorded = isinstance(record, dict) and record.get("step_key") == step.key and record.get("cursor") == job["cursor"]
            channel_id = record.get("channel_id") if recorded else self.notice_channel_id(job, kind, step)
            if not channel_id or self.client.user is None:
                return
            channel = await self.fetch_channel(int(channel_id))
            def matches(message: Any) -> bool:
                if (getattr(getattr(message, "author", None), "id", None) != self.client.user.id or
                        getattr(getattr(message, "channel", None), "id", None) != channel.id or
                        message.id == channel.id):  # never delete a forum starter
                    return False
                # A notice is not part of the publication registry. Protect
                # all registered messages even if a damaged record points there.
                if any(str(v.get("channel_id")) == str(channel.id) and str(v.get("message_id")) == str(message.id)
                       for v in self.registry["messages"].values()):
                    return False
                content = getattr(message, "content", "")
                if recorded:
                    return (str(message.id) == str(record.get("message_id")) and
                            hashlib.sha256(content.encode("utf-8")).hexdigest() == record.get("content_sha256") and
                            f"Job: `{job['job_id']}`" in content and format_stop_step(step) in content)
                return content == expected
            if recorded:
                message = await channel.fetch_message(int(record["message_id"]))
                if not matches(message):
                    LOGGER.warning("Checkpoint notice %s did not match job %s; left untouched", record["message_id"], job["job_id"])
                    return
            else:
                # Upgrade compatibility: no stored ID in older jobs. Never
                # delete by a ping, substring, author, or proximity alone.
                found = [msg async for msg in channel.history(limit=100) if matches(msg)]
                if len(found) != 1:
                    LOGGER.info("Legacy checkpoint notice for %s: %s exact matches; no deletion", job["job_id"], len(found))
                    return
                message = found[0]
            await message.delete()
            job.pop("checkpoint_notice", None)
            LOGGER.info("Removed checkpoint notice %s for %s", message.id, job["job_id"])
        except discord.NotFound:
            job.pop("checkpoint_notice", None)
        except Exception as exc:
            LOGGER.warning("Checkpoint notice cleanup skipped for %s: %s", job["job_id"], exc)

    async def notify_stop(self, job: dict[str, Any], kind: str,
                          step: Step | None = None) -> None:
        """Ping the invoking admin at a pause/failure/completion; never block publishing."""
        message = notification_message(job, kind, step,
                                       last_link=self.last_published_link(step))
        channel_id = self.notice_channel_id(job, kind, step)
        user_id = job.get("notify_user_id")
        if not channel_id and not user_id:  # Legacy job started before notifications.
            return
        if channel_id:
            try:
                channel = self.client.get_channel(int(channel_id))
                if channel is None:
                    channel = await self.client.fetch_channel(int(channel_id))
                sent = await channel.send(message, allowed_mentions=discord.AllowedMentions(
                    users=True, roles=False, everyone=False))
                # Do not send a duplicate DM if recording a successful send fails.
                if kind in ("checkpoint", "paused"):
                    try:
                        self.remember_checkpoint_notice(job, step, sent, message)
                    except Exception as exc:
                        LOGGER.warning("Could not save checkpoint notice ID for %s: %s", job["job_id"], exc)
                return
            except (discord.HTTPException, AttributeError, ValueError, TypeError, OSError) as exc:
                LOGGER.warning("Could not notify publication channel %s: %s", channel_id, exc)
        if user_id:
            try:
                user = self.client.get_user(int(user_id))
                if user is None:
                    user = await self.client.fetch_user(int(user_id))
                await user.send(message, allowed_mentions=discord.AllowedMentions.none())
            except (discord.HTTPException, AttributeError, ValueError, TypeError, OSError) as exc:
                LOGGER.warning("Could not DM publication initiator %s: %s", user_id, exc)

    def progress_directory(self, job_id: str) -> Path:
        self.job_path(job_id)  # validate the ID before using it as a path
        return ROOT / "progress" / job_id

    def progress_path(self, job_id: str, resource: str, point: int) -> Path:
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", resource):
            raise PublicationError("Invalid progress resource identifier")
        if not isinstance(point, int) or point < 1:
            raise PublicationError("Invalid progress completion cursor")
        return self.progress_directory(job_id) / f"rosy-progress-{job_id}-{point:05d}-{resource}.json"

    def initialize_progress_exports(self, job: dict[str, Any]) -> None:
        # Existing jobs predate snapshots. Do not pretend to have historical
        # snapshots of work that was already completed before this upgrade.
        if "progress_snapshot_start_cursor" not in job:
            job["progress_snapshot_start_cursor"] = int(job.get("cursor", 0))
            job["progress_exports"] = {}
            self.save_job(job)
        else:
            job.setdefault("progress_exports", {})

    def write_progress_snapshot(self, path: Path, job: dict[str, Any],
                                document: dict[str, Any], resource: str,
                                point: int, keys: set[str]) -> None:
        """One JSON containing copies of the three actual saved state files.

        The frozen manifest is not edited to insert permalinks: published-links
        contains the resolved URLs, and the job contains the frozen plan and
        cursor. No .env, credentials or unrelated bot files are exported.
        """
        title = next((r.get("title", resource) for r in document.get("resources", [])
                      if r.get("id") == resource),
                     "Final document directory" if resource == "master_index" else resource)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, {
            "format": "rosehaven-publication-progress-v1",
            "captured_utc": timestamp(),
            "guild_id": str(self.guild_id), "job_id": job["job_id"],
            "completed_resource": resource, "completed_resource_title": title,
            "resource_completion_cursor": point, "captured_cursor": int(job["cursor"]),
            "step_count": job["step_count"], "status": job["status"],
            "publication_mode": job.get("publication_mode", "manifest"),
            "resource_message_count": sum(v.get("resource") == resource for v in self.registry["messages"].values()),
            "planned_resource_messages_completed": len(keys),
            "total_registered_messages": len(self.registry["messages"]),
            "total_registered_anchors": len(self.registry["anchors"]),
            "files": {
                "published-links.json": self.registry,
                f"jobs/{job['job_id']}.json": job,
                f"jobs/{job['job_id']}.manifest.json": document,
            },
        })

    async def send_progress_snapshot(self, job: dict[str, Any], resource: str,
                                     path: Path, point: int) -> None:
        """Deliver to the job's original command channel, never a public fallback.

        The initiating administrator chooses the audience by starting the job
        in a private staff channel. Other role/member overwrites must also be
        restricted by that administrator; the default-role check is a minimum
        guard, not a complete staff-only access audit.
        """
        user_id = int(job.get("notify_user_id") or 0)
        channel_id = int(job.get("notify_channel_id") or 0)
        if not user_id or not channel_id:
            raise PublicationError("No initiating administrator or command channel recorded for this job")
        guild = self.client.get_guild(self.guild_id)
        if guild is None:
            raise PublicationError("Guild unavailable for progress-export authorization")
        member = await guild.fetch_member(user_id)
        if not member.guild_permissions.administrator:
            raise PublicationError("The initiating member is no longer a server administrator")
        # Fetch fresh channel data rather than relying on cached overwrites.
        channel = await self.client.fetch_channel(channel_id)
        if getattr(getattr(channel, "guild", None), "id", None) != self.guild_id:
            raise PublicationError("Progress export channel is not in the configured guild")
        visibility_channel = channel
        if isinstance(channel, discord.Thread):
            if not channel.parent_id:
                raise PublicationError("Progress export thread has no accessible parent")
            visibility_channel = await self.client.fetch_channel(channel.parent_id)
            if getattr(getattr(visibility_channel, "guild", None), "id", None) != self.guild_id:
                raise PublicationError("Progress export thread parent is not in the configured guild")
        if visibility_channel.permissions_for(guild.default_role).view_channel:
            raise PublicationError("Progress snapshots contain staff documentation; the original command channel must not be visible to @everyone")
        if not callable(getattr(channel, "send", None)):
            raise PublicationError("The original command channel cannot receive attachments")
        attachment = discord.File(path, filename=path.name)
        try:
            await channel.send(discord_clip(
                f"**Publication progress saved:** `{resource}`\n"
                f"Job `{job['job_id']}` | completed document at step {point}/{job['step_count']}.\n"
                "Cumulative snapshot: saved manifest, execution plan, and all registered links. "
                "Contains staff documentation; keep it private."),
                file=attachment, allowed_mentions=discord.AllowedMentions.none())
        finally:
            attachment.close()

    async def export_completed_resources(self, job: dict[str, Any], document: dict[str, Any],
                                         points: dict[str, tuple[int, set[str]]],
                                         footer_keys: dict[str, set[str]],
                                         attempted: set[str]) -> None:
        """Save before delivery; do not block publication on an export failure.

        A stable per-job file and receipt suppress duplicate exports on normal
        resumes. If the process dies during attachment delivery, the saved snapshot may
        be sent again (Discord offers no transactional attachment receipt).
        """
        start = int(job.get("progress_snapshot_start_cursor", job.get("cursor", 0)))
        cursor = int(job["cursor"])
        receipts = job.setdefault("progress_exports", {})
        for resource, (point, keys) in points.items():
            if point <= start or point > cursor or resource in attempted:
                continue
            if resource in receipts and receipts[resource].get("delivery") in ("sent", "failed"):
                continue
            if job.get("pending") or job.get("required_bindings"):
                continue
            if not (keys | footer_keys.get(resource, set())).issubset(self.registry["messages"]):
                continue
            # At the last step of the job, let the runner mark it completed
            # before capturing the final snapshot, rather than saving "running".
            if point == len(job.get("plan_steps", [])) and job["status"] != "completed":
                continue
            attempted.add(resource)
            try:
                path = self.progress_path(job["job_id"], resource, point)
                if not path.exists():
                    self.write_progress_snapshot(path, job, document, resource, point, keys)
                receipts[resource] = {"cursor": point, "filename": path.name, "delivery": "saved"}
                self.save_job(job)
            except Exception as exc:
                LOGGER.warning("Could not save progress snapshot for %s/%s: %s", job["job_id"], resource, exc)
                continue
            try:
                await asyncio.wait_for(self.send_progress_snapshot(job, resource, path, point), timeout=45)
                receipts[resource]["delivery"] = "sent"
                receipts[resource]["delivery_channel_id"] = str(job["notify_channel_id"])
            except asyncio.CancelledError:
                # Snapshot survives; a resume may retry the unfinished attachment.
                raise
            except Exception as exc:
                receipts[resource]["delivery"] = "failed"
                LOGGER.warning("Could not deliver progress snapshot %s; retrieve with /publish_progress: %s", path.name, exc)
            try:
                self.save_job(job)
            except Exception as exc:
                LOGGER.warning("Could not save progress delivery receipt for %s: %s", path.name, exc)

    def find_progress_snapshot(self, job: dict[str, Any], resource: str = "") -> Path:
        if str(job.get("guild_id")) != str(self.guild_id):
            raise PublicationError("This job belongs to a different guild")
        directory = self.progress_directory(job["job_id"])
        if resource and not re.fullmatch(r"[a-z][a-z0-9_-]*", resource):
            raise PublicationError("Use an exact resource ID from /publish_points")
        paths = sorted(directory.glob(f"rosy-progress-{job['job_id']}-*.json"), reverse=True)
        if resource:
            paths = [path for path in paths if re.fullmatch(
                rf"rosy-progress-{job['job_id']}-[0-9]+-{re.escape(resource)}\.json", path.name)]
        if not paths:
            raise PublicationError("No matching completion snapshot yet. Snapshots begin with documents finished after installing this update.")
        return paths[0]

    def prepare_plan(self, document: dict[str, Any], *, channel: str = "",
                     phase: str = "all") -> tuple[Plan, Plan]:
        """Compile the complete manifest, then constrain the *execution* to one channel.

        Existing registry anchors can satisfy cross-channel links, but a not-yet-
        published anchor elsewhere in the JSON never counts as an existing URL.
        """
        anchors = set(self.registry["anchors"])
        manual = set(self.registry["manual_links"])
        scoped = bool(channel.strip()) or phase != "all"
        # For a one-channel content/navigation run, unrelated draft resources
        # need not be publication-ready. Compile only the selected destination
        # while resolving cross-channel links against the permanent registry.
        source = document
        if channel.strip():
            targets = selected_destinations(document, channel)
            resources = [r for r in document.get("resources", [])
                         if isinstance(r, dict) and r.get("destination") in targets]
            master = document.get("master_index")
            need_master = (phase in ("all", "master") and
                           isinstance(master, dict) and master.get("destination") in targets)
            if resources and not need_master:
                source = dict(document)
                source["resources"] = resources
                source["destinations"] = {key: document["destinations"][key] for key in targets}
                source.pop("master_index", None)
        full = compile_plan(source, known_anchors=anchors, known_manual=manual,
                            verify_links=not scoped)
        if scoped or document.get("settings", {}).get("pause_between_destinations"):
            plan = select_plan(document, full, channel=channel, phase=phase,
                               known_anchors=anchors, known_manual=manual)
        else:
            plan = full
        return plan, full

    async def pace_plan(self, document: dict[str, Any], plan: Plan, mode: str,
                        *, registry: dict[str, Any] | None = None) -> Plan:
        if mode == "manifest":
            return plan
        if mode not in PUBLICATION_MODES:
            raise PublicationError("Unknown publication mode")
        if not document.get("settings", {}).get("finish_documents_as_you_go"):
            raise PublicationError("This mode requires complete-document publication; use manifest mode for interleaved sections")
        forums = set()
        if mode == "each_forum":
            for key in {s.destination for s in plan.steps if s.destination}:
                dest = document["destinations"][key]
                kind = dest["type"]
                if kind == "forum":
                    forums.add(key)
                elif kind in ("auto", "thread"):
                    chan = await self.fetch_channel(int(dest["thread_id"] if kind == "thread" else dest["channel_id"]))
                    if isinstance(chan, discord.ForumChannel) or (isinstance(chan, discord.Thread) and
                            isinstance(chan.parent, discord.ForumChannel)):
                        forums.add(key)
        reg = self.registry if registry is None else registry
        started = {v.get("resource") for v in reg["messages"].values()}
        return apply_publication_mode(plan, mode, forums, started_resources=started)

    def make_job(self, document: dict[str, Any], plan: Plan, *,
                 channel: str = "", phase: str = "all", mode: str = "manifest",
                 emoji_markup: dict[str, str] | None = None,
                 notify_user_id: int | None = None,
                 notify_channel_id: int | None = None,
                 initial_status: str = "ready", continuation: bool = False,
                 manual_registry: dict[str, str] | None = None,
                 retired_manual_links: dict[str, str] | None = None,
                 renew_manual_keys: set[str] | None = None) -> dict[str, Any]:
        if self.resetting and not continuation:
            raise PublicationError("Cannot create a publication job during a state reset")
        job_id = uuid4().hex[:16]
        job = {
            "job_id": job_id, "status": initial_status, "guild_id": str(self.guild_id),
            "manifest_sha256": fingerprint(document), "cursor": 0,
            "channel_selector": channel, "publication_phase": phase, "publication_mode": mode,
            "step_count": len(plan.steps), "message_count": plan.message_count,
            "created_utc": timestamp(), "updated_utc": timestamp(),
            "notify_user_id": str(notify_user_id) if notify_user_id else None,
            "notify_channel_id": str(notify_channel_id) if notify_channel_id else None,
            "current_step": None,
            "pause_reason": None, "error": None, "pending": None,
            "manual_links": {key: value for key, value in (self.registry["manual_links"] if manual_registry is None else manual_registry).items()
                             if key in document.get("manual_links", [])},
            "required_bindings": [],
            "emoji_markup": dict(emoji_markup or {}),
            "success_count": 0, "edit_count": 0, "unchanged_count": 0,
            "plan_steps": [s.as_dict() for s in plan.steps],
            "continuation": continuation,
            "progress_snapshot_start_cursor": 0, "progress_exports": {},
        }
        if retired_manual_links:
            job["retired_manual_links"] = dict(retired_manual_links)
        if renew_manual_keys:
            job["renew_manual_keys"] = sorted(renew_manual_keys)
        job["plan_sha256"] = fingerprint({"steps": job["plan_steps"]})
        write_json(self.manifest_path(job_id), document)
        self.save_job(job)
        return job

    def validate_job_document(self, job: dict[str, Any]) -> tuple[dict[str, Any], Plan]:
        document = read_json(self.manifest_path(job["job_id"]))
        if fingerprint(document) != job["manifest_sha256"]:
            raise PublicationError("Saved publication JSON changed; refusing to resume")
        if str(document.get("guild_id")) != str(self.guild_id):
            raise PublicationError("Publication belongs to a different Discord server")
        saved_steps = job.get("plan_steps")
        if saved_steps is not None:
            if (not isinstance(saved_steps, list) or len(saved_steps) != job.get("step_count")
                    or fingerprint({"steps": saved_steps}) != job.get("plan_sha256")):
                raise PublicationError("Saved execution plan failed its integrity check")
            plan = Plan(steps=[Step(**step) for step in saved_steps])
        else:
            # Legacy jobs did not freeze the compiled order. A growing registry
            # can move deferred footers and therefore change a numeric cursor.
            # Never silently resume a shifted plan. An explicit redo can migrate it.
            plan, _ = self.prepare_plan(document,
                                        channel=job.get("channel_selector", ""),
                                        phase=job.get("publication_phase", "all"))
            cursor = int(job.get("cursor", 0))
            if cursor:
                current = job.get("current_step")
                expected = {plan.steps[i].key for i in (cursor - 1, cursor) if 0 <= i < len(plan.steps)}
                if len(plan.steps) != job.get("step_count") or not current or current.get("key") not in expected:
                    raise PublicationError("Legacy execution order may have shifted. Use /publish_redo on the last forum destination instead of replaying a stale cursor.")
                # Ensure all completed send steps have durable registry records.
                if any(step.kind == "send" and step.key not in self.registry["messages"]
                       for step in plan.steps[:cursor]):
                    raise PublicationError("Legacy cursor would skip an unpublished message; use /publish_redo.")
            if not plan.issues:
                job["plan_steps"] = [s.as_dict() for s in plan.steps]
                job["plan_sha256"] = fingerprint({"steps": job["plan_steps"]})
                job["step_count"] = len(plan.steps)
                job["message_count"] = plan.message_count
                self.save_job(job)
        if plan.issues:
            raise PublicationError("Publisher manifest validation failed: " + "; ".join(plan.issues[:8]))
        if not 0 <= int(job.get("cursor", 0)) <= len(plan.steps):
            raise PublicationError("Saved job cursor is invalid")
        return document, plan

    async def fetch_channel(self, channel_id: int) -> Any:
        channel = self.client.get_channel(channel_id)
        if channel is None:
            channel = await self.client.fetch_channel(channel_id)
        if getattr(getattr(channel, "guild", None), "id", None) != self.guild_id:
            raise PublicationError(f"Channel {channel_id} is not in the configured guild")
        return channel

    async def resolve_custom_emojis(self, plan: Plan) -> tuple[dict[str, str], list[str]]:
        """Resolve custom emoji shortcodes; never publish raw :name: text.

        This uses cached guild emojis first and, when necessary, Discord's
        emoji-list endpoint. Preview and publish share the same validation.
        """
        required = set().union(*(custom_emoji_names(step.content)
                                  for step in plan.steps if step.kind == "send"))
        if not required:
            return {}, []
        guild = self.client.get_guild(self.guild_id)
        if guild is None:
            return {}, ["Cannot inspect Rosehaven emojis: guild unavailable to bot"]
        # ROSY-ANY-EMOJI: any emoji name; Rosehaven first, then other servers Rosy is in.
        available = {item.name: item for item in getattr(guild, "emojis", [])}
        missing = required - set(available)
        if missing:
            try:
                fetched = await guild.fetch_emojis()
                available.update({item.name: item for item in fetched})
            except (discord.HTTPException, AttributeError) as exc:
                LOGGER.warning("Could not refresh guild emojis: %s", exc)
        external: dict[str, Any] = {}
        for item in getattr(self.client, "emojis", None) or []:
            if getattr(item, "available", True) and item.name not in available:
                external.setdefault(item.name, item)

        def find_emoji(name: str) -> Any:
            for pool in (available, external):
                if name in pool:
                    return pool[name]
            folded = name.lower()
            for pool in (available, external):
                hits = [item for key, item in pool.items() if key.lower() == folded]
                if len(hits) == 1:
                    return hits[0]
            return None

        found = {name: find_emoji(name) for name in required}
        missing = sorted(name for name, item in found.items() if item is None)
        if missing:
            return {}, ["Unrecognized custom emoji(s): " +
                        ", ".join(f":{name}:" for name in missing) +
                        ". Rosy checked Rosehaven and every other server it is in. Add the emoji, "
                        "fix its name in the JSON, paste its full <:name:id> markup, or write "
                        "\\:name: if it is meant to be plain text."]
        result = {}
        for name in sorted(required):
            emoji = found[name]
            flag = "a" if getattr(emoji, "animated", False) else ""
            result[name] = f"<{flag}:{emoji.name}:{emoji.id}>"
        return result, []

    async def assess_destinations(self, document: dict[str, Any], plan: Plan) -> list[str]:
        issues: list[str] = []
        used_keys = {step.destination for step in plan.steps if step.destination}
        destinations = validate_destinations({"destinations": {
            key: value for key, value in document["destinations"].items() if key in used_keys}})
        guild = self.client.get_guild(self.guild_id)
        if guild is None:
            issues.append("Guild was not available to bot; cannot verify publishing destinations")
            return issues
        audience: dict[str, str] = {
            r["id"]: r.get("audience", "public") for r in document.get("resources", [])
            if isinstance(r, dict) and isinstance(r.get("id"), str)
        }
        staff_destinations = {
            step.destination for step in plan.steps
            if step.destination and audience.get(step.resource) == "staff"
        }
        master = document.get("master_index")
        if isinstance(master, dict) and master.get("include_staff") is True:
            staff_destinations.add(master.get("destination"))
        for key, dest in destinations.items():
            try:
                kind = dest["type"]
                channel_id = int(dest["forum_id"] if kind == "forum" else
                                 dest["thread_id"] if kind == "thread" else dest["channel_id"])
                chan = await self.fetch_channel(channel_id)
                actual = type(chan).__name__
                if kind == "forum" and not isinstance(chan, discord.ForumChannel):
                    raise PublicationError(f"expected a forum channel, found {actual} ({channel_id})")
                if kind == "thread" and not isinstance(chan, discord.Thread):
                    raise PublicationError(f"expected a Discord thread, found {actual} ({channel_id})")
                if kind == "channel" and not isinstance(chan, discord.TextChannel):
                    raise PublicationError(f"expected an ordinary text/news channel, found {actual} ({channel_id}). "
                                           "Use type: auto for a forum or thread destination")
                if kind == "auto" and not isinstance(chan, (discord.TextChannel, discord.ForumChannel, discord.Thread)):
                    raise PublicationError(f"unsupported destination type {actual} ({channel_id}); "
                                           "requires a text channel, thread, or forum")
                if any(st.reservation and st.destination == key for st in plan.steps):
                    if not isinstance(chan, discord.ForumChannel) or dest.get("thread_id"):
                        raise PublicationError("Early reservation requires a new forum post, not a fixed channel/thread. "
                                               "Declare a text destination as type: channel or disable reserve.")
                if kind == "forum" and dest.get("thread_id"):
                    thread = await self.fetch_channel(int(dest["thread_id"]))
                    if not isinstance(thread, discord.Thread) or thread.parent_id != chan.id:
                        raise PublicationError("thread_id is not a thread of this forum")
                if dest.get("forum_per_resource") and (not isinstance(chan, discord.ForumChannel) or dest.get("thread_id")):
                    raise PublicationError("forum_per_resource requires a forum that creates independent posts")
                if isinstance(chan, discord.ForumChannel):
                    settings = dest.get("create_thread", {})
                    valid_tags = {str(tag.id) for tag in chan.available_tags}
                    relevant = [r for r in document.get("resources", []) if r.get("destination") == key
                                and any(st.resource == r.get("id") for st in plan.steps)]
                    tag_sets = [r.get("forum_tag_ids", settings.get("tag_ids", [])) for r in relevant] or [settings.get("tag_ids", [])]
                    if any("forum_tag_ids" in r for r in relevant) and not dest.get("forum_per_resource"):
                        raise PublicationError("Per-resource forum tags require forum_per_resource")
                    invalid_tags = {str(x) for ts in tag_sets for x in ts} - valid_tags
                    if invalid_tags:
                        raise PublicationError(f"forum tag IDs do not exist: {sorted(invalid_tags)}")
                    if (not (kind == "forum" and dest.get("thread_id"))
                            and getattr(getattr(chan, "flags", None), "require_tag", False)
                            and any(not ts for ts in tag_sets)):
                        available = ", ".join(f"{tag.name} ({tag.id})" for tag in chan.available_tags)
                        available = available or "no tags defined in this forum"
                        issues.append(f"Destination '{key}' requires at least one forum tag; "
                                      f"available: {available}. "
                                      "Select appropriate tag IDs with scripts/configure_forum_tags.py")
                rights_channel = chan.parent if isinstance(chan, discord.Thread) else chan
                if rights_channel is None:
                    raise PublicationError(f"thread parent is unavailable for {channel_id}")
                if key in staff_destinations and rights_channel.permissions_for(guild.default_role).view_channel:
                    issues.append(f"SECURITY: destination '{key}' ({chan.id}) permits @everyone View Channel, but contains staff content")
                me = guild.me
                if me is None:
                    issues.append(f"Destination '{key}': bot member unavailable; cannot verify permissions")
                else:
                    permissions = rights_channel.permissions_for(me)
                    if not permissions.view_channel:
                        issues.append(f"Destination '{key}' denies the bot View Channel")
                    # Asset blocks are sent as image URLs and need Embed Links
                    # to display as images instead of bare links.
                    uses_image_links = any(
                        step.destination == key and step.kind == "send" and
                        step.content.strip().startswith("{{asset:")
                        for step in plan.steps
                    )
                    if uses_image_links and not getattr(permissions, "embed_links", True):
                        issues.append(f"Destination '{key}' denies Embed Links; header, footer and divider images will not preview")
                    if isinstance(chan, discord.ForumChannel):
                        # Creating a forum post needs more than Send Messages.
                        if kind == "forum" and dest.get("thread_id"):
                            if not permissions.send_messages_in_threads:
                                issues.append(f"Destination '{key}' denies Send Messages in Threads")
                        else:
                            # Discord forum post creation uses SEND_MESSAGES, not
                            # CREATE_PUBLIC_THREADS (which is ignored for forums).
                            if not permissions.send_messages:
                                issues.append(f"Destination '{key}' denies Send Messages (required to create forum posts)")
                            if not permissions.send_messages_in_threads:
                                issues.append(f"Destination '{key}' denies Send Messages in Threads")
                    elif isinstance(chan, discord.Thread):
                        if not permissions.send_messages_in_threads:
                            issues.append(f"Destination '{key}' denies Send Messages in Threads")
                    elif not permissions.send_messages:
                        issues.append(f"Destination '{key}' denies the bot Send Messages")
            except (discord.HTTPException, PublicationError, ValueError) as exc:
                issues.append(f"Destination '{key}' invalid/inaccessible: {exc}")
        return issues

    async def describe_destinations(self, document: dict[str, Any], plan: Plan) -> list[str]:
        """Give preview users the real Discord types, without creating anything."""
        used_keys = list(dict.fromkeys(step.destination for step in plan.steps if step.destination))
        lines: list[str] = []
        for key in used_keys:
            dest = document["destinations"][key]
            kind = dest["type"]
            channel_id = int(dest["forum_id"] if kind == "forum" else
                             dest["thread_id"] if kind == "thread" else dest["channel_id"])
            try:
                chan = await self.fetch_channel(channel_id)
                label = f"{key} -> {type(chan).__name__} #{getattr(chan, 'name', channel_id)} ({channel_id})"
                if kind == "auto" and isinstance(chan, discord.ForumChannel):
                    if dest.get("forum_per_resource"):
                        resources = {step.resource for step in plan.steps if step.destination == key}
                        label += f"; dedicated forum post per resource ({len(resources)})"
                    else:
                        label += "; dedicated documentation forum post"
                lines.append(label)
            except (discord.HTTPException, PublicationError) as exc:
                lines.append(f"{key} -> UNAVAILABLE ({exc})")
        return lines

    @staticmethod
    def _is_interleaved_order(plan: Plan) -> bool:
        # A footer can be legitimately followed by content from a different
        # resource when the full publication is compiled chronologically.
        seen_footer = False
        for step in plan.steps:
            if step.stage == "footers":
                seen_footer = True
            elif step.stage == "substantive" and seen_footer:
                return True
        return False

    def validate_registry_structure(self, plan: Plan, full_plan: Plan | None = None,
                                    *, selected_resources: set[str] | None = None,
                                    selected_stages: set[str] | None = None,
                                    document: dict[str, Any] | None = None) -> list[str]:
        """Check edited messages and insertion order without touching unrelated channels.

        A content-only pass must not consider intentionally omitted navigation
        messages deleted. Conversely, new content cannot be inserted before
        previously posted indexes/footers in the same channel's history.
        """
        issues: list[str] = []
        stored = self.registry["messages"]
        planned = [s for s in plan.steps if s.kind == "send"]
        scoped_resources = (selected_resources if selected_resources is not None
                            else {s.resource for s in planned if s.resource and s.resource != "master_index"})
        selected_stages = selected_stages or {"substantive", "indexes", "footers", "master"}
        for step in planned:
            previous = stored.get(step.key)
            if previous and previous.get("destination") != step.destination:
                issues.append(f"{step.key}: original message is in {previous.get('destination')}, "
                              f"not {step.destination}; cannot move a Discord message")

        for rid in scoped_resources:
            for stage in ("substantive", "indexes", "footers"):
                if stage not in selected_stages:
                    continue
                previous = [key for key, value in stored.items()
                            if value.get("resource") == rid and value.get("stage") == stage]
                proposed = [step.key for step in planned
                            if step.resource == rid and step.stage == stage]
                if previous and previous != proposed[:len(previous)]:
                    issues.append(f"{rid} ({stage}): published message chunks/order changed. "
                                  "Discord cannot insert or remove a message between existing posts. "
                                  "Edit stable blocks in place, or plan a manual rebuild.")
        if "master" in selected_stages:
            previous = [key for key, value in stored.items() if value.get("stage") == "master"]
            proposed = [step.key for step in planned if step.stage == "master"]
            if previous and previous != proposed and proposed:
                issues.append("master_index: master message count/order changed; review before replacing")

        # A new message may be appended, but cannot be inserted before an
        # already published later step in the same Discord destination.
        all_planned = [s for s in (full_plan or plan).steps if s.kind == "send"]
        full_positions = {s.key: i for i, s in enumerate(all_planned)}
        rank = {"substantive": 0, "indexes": 1, "footers": 2, "master": 3}
        reported: set[str] = set()
        def physical_group(dest_key, resource):
            d = (document or {}).get("destinations", {}).get(dest_key, {})
            if d.get("forum_per_resource") and not d.get("thread_id"):
                return ("forum-resource", dest_key, resource)
            # Independent forum posts under the same parent are not a shared
            # message stream, even if their manifest destination is 'auto'.
            if not d.get("thread_id") and (d.get("type") == "forum" or
                    d.get("type") == "auto" and (dest_key in self.registry["destinations"] or
                        any(s.reservation and s.destination == dest_key for s in planned))):
                return ("forum-post", dest_key)
            if d:
                return ("location", str(d.get("thread_id") or d.get("channel_id") or d.get("forum_id")))
            return ("destination", dest_key)
        for step in planned:
            if step.key in stored:
                continue
            for old_key, old in stored.items():
                if physical_group(old.get("destination"), old.get("resource")) != physical_group(step.destination, step.resource):
                    continue
                if (old_key in full_positions and step.key in full_positions
                        and full_positions[old_key] > full_positions[step.key]):
                    if step.key not in reported:
                        issues.append(f"{step.key}: cannot publish a new message before "
                                      f"already-posted {old_key} in the same channel. "
                                      "Publication order would be incorrect.")
                        reported.add(step.key)
                    break
                if (not self._is_interleaved_order(full_plan or plan) and
                    rank.get(old.get("stage"), -1) > rank.get(step.stage, -1)):
                    if step.key not in reported:
                        issues.append(f"{step.key}: cannot append new {step.stage} messages "
                                      f"after existing {old.get('stage')} messages in the same channel. "
                                      "Use an empty destination or a controlled rebuild.")
                        reported.add(step.key)
                    break

        # Already-published keys cannot be edited during write-once rollout.
        # Detect reordered step keys when existing messages share a channel.
        by_destination: dict[tuple, list[Step]] = {}
        for step in planned:
            by_destination.setdefault(physical_group(step.destination, step.resource), []).append(step)
        for dest, steps in by_destination.items():
            existing_ids = [int(stored[s.key]["message_id"]) for s in steps if s.key in stored]
            if existing_ids != sorted(existing_ids):
                issues.append(f"Destination '{dest}': JSON message order disagrees with existing Discord message IDs")
        return list(dict.fromkeys(issues))

    def _url_map(self) -> dict[str, str]:
        return {key: item["url"] for key, item in self.registry["anchors"].items()
                if isinstance(item, dict) and isinstance(item.get("url"), str)}

    def _record_message(self, step: Step, message: discord.Message, content: str) -> None:
        self.registry["messages"][step.key] = {
            "message_id": str(message.id), "channel_id": str(message.channel.id),
            "url": message.jump_url, "hash": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "destination": step.destination, "stage": step.stage,
            "resource": step.resource, "embed_url": step.embed_url,
            "updated_utc": timestamp(),
            "references": [key for kind, key in TEMPLATE.findall(step.content) if kind == "url"],
        }
        manual_refs = [key for kind, key in TEMPLATE.findall(step.content) if kind == "manual"]
        if manual_refs:
            self.registry["messages"][step.key]["manual_references"] = manual_refs
        if step.anchor:
            self.registry["anchors"][step.anchor] = {
                "message_key": step.key, "message_id": str(message.id),
                "channel_id": str(message.channel.id), "url": message.jump_url,
            }
        if step.resource and step.resource not in self.registry["anchors"] and step.stage == "substantive":
            self.registry["anchors"][step.resource] = {
                "message_key": step.key, "message_id": str(message.id),
                "channel_id": str(message.channel.id), "url": message.jump_url,
            }
        self.persist_registry()

    async def _resolve_forum_post(self, document: dict[str, Any], step: Step, content: str,
                                  job: dict[str, Any], forum: discord.ForumChannel,
                                  dest: dict[str, Any]) -> tuple[Any, discord.Message | None]:
        """Create a single stable forum post, or resume its existing registered thread."""
        registry_key = step.destination
        if dest.get("forum_per_resource"):
            registry_key = f"{step.destination}::{step.resource}"
        old = self.registry["destinations"].get(registry_key)
        if old:
            if step.reservation:
                # perform_step already checked the existing starter message.
                # A mapping without its starter record is not safe to reuse.
                raise PublicationError("Forum reservation already has a thread mapping but no starter record; reconcile before resuming")
            if str(old.get("forum_id")) != str(forum.id):
                raise PublicationError("Previously created forum destination was reassigned to another parent")
            thread = await self.fetch_channel(int(old["thread_id"]))
            if not isinstance(thread, discord.Thread) or thread.parent_id != forum.id:
                raise PublicationError("Previously created documentation forum thread is inaccessible or was moved")
            return thread, None
        if step.stage != "substantive":
            raise PublicationError(f"Cannot begin a forum post with {step.stage} content. "
                                   "Publish phase:content for this destination first")
        settings = dest.get("create_thread", {})
        resource = next((r for r in document.get("resources", []) if r.get("id") == step.resource), None)
        if dest.get("forum_per_resource") or not settings.get("name"):
            name = (resource or {}).get("title", step.resource or "Documentation")
        else:
            name = settings["name"]
        name = re.sub(r"\s+", " ", name).strip()[:100]
        if not name:
            raise PublicationError("Forum documentation title was empty")
        tag_ids = (resource or {}).get("forum_tag_ids", settings.get("tag_ids", [])) if dest.get("forum_per_resource") else settings.get("tag_ids", [])
        tags = [t for t in forum.available_tags if str(t.id) in {str(x) for x in tag_ids}]
        # Preserve write-once behavior: pending state precedes the API call; no duplicate retry.
        job["pending"] = {"key": step.key, "operation": "forum_create", "destination": step.destination,
                          "registry_key": registry_key, "content": content,
                          "embed_url": step.embed_url,
                          "created_utc": timestamp(), "forum_id": str(forum.id)}
        self.save_job(job)
        thread_options: dict[str, Any] = {"name": name, "content": content,
                    "applied_tags": tags, "allowed_mentions": discord.AllowedMentions.none(),
                    "reason": REASON}
        if step.embed_url:
            hero = discord.Embed()
            hero.set_image(url=step.embed_url)
            thread_options["embed"] = hero
        made = await send_with_rate_limit_retry(lambda: forum.create_thread(**thread_options))
        thread, message = made.thread, made.message
        self.registry["destinations"][registry_key] = {
            "thread_id": str(thread.id), "forum_id": str(forum.id), "name": thread.name,
        }
        self.persist_registry()
        self._record_message(step, message, content)
        # Documentation posts are intentionally not pinned; administrators
        # manage forum pins manually. No pin API calls are made here.
        job["pending"] = None
        self.save_job(job)
        return thread, message

    async def resolve_destination(self, document: dict[str, Any], step: Step, content: str,
                                  job: dict[str, Any]) -> tuple[Any, discord.Message | None]:
        assert step.destination is not None
        dest = document["destinations"][step.destination]
        kind = dest["type"]
        if kind in ("channel", "auto"):
            channel = await self.fetch_channel(int(dest["channel_id"]))
            if step.reservation and not isinstance(channel, discord.ForumChannel):
                raise PublicationError("Reserved destination is not a forum; refusing to publish starter in a fixed channel")
            if isinstance(channel, discord.TextChannel):
                return channel, None
            if kind == "auto":
                if isinstance(channel, discord.Thread):
                    return channel, None
                if isinstance(channel, discord.ForumChannel):
                    return await self._resolve_forum_post(document, step, content, job, channel, dest)
            raise PublicationError(f"Destination '{step.destination}' resolves to {type(channel).__name__}; "
                                   "expected a text channel" + (", forum, or thread" if kind == "auto" else ""))
        if kind == "thread":
            thread = await self.fetch_channel(int(dest["thread_id"]))
            if not isinstance(thread, discord.Thread):
                raise PublicationError("Destination changed; not a thread")
            return thread, None
        if dest.get("thread_id"):
            if step.reservation:
                raise PublicationError("Cannot reserve an existing fixed forum thread")
            thread = await self.fetch_channel(int(dest["thread_id"]))
            if not isinstance(thread, discord.Thread) or thread.parent_id != int(dest["forum_id"]):
                raise PublicationError("Forum thread does not belong to specified parent")
            return thread, None
        forum = await self.fetch_channel(int(dest["forum_id"]))
        if not isinstance(forum, discord.ForumChannel):
            raise PublicationError(f"Forum destination is not a forum: {type(forum).__name__}")
        return await self._resolve_forum_post(document, step, content, job, forum, dest)

    async def _recover_pending(self, job: dict[str, Any], plan: Plan, document: dict[str, Any]) -> bool:
        pending = job.get("pending")
        if not pending:
            return True
        key = pending.get("key")
        if key in self.registry["messages"]:
            job["pending"] = None
            self.save_job(job)
            return True
        if pending.get("operation") == "forum_create":
            job["status"] = "blocked"
            job["error"] = ("An earlier forum creation may have succeeded before its thread ID could be saved. "
                            "Check the forum manually; publication will not create a duplicate thread automatically.")
            self.save_job(job)
            return False
        # For ordinary sends, try recovering the message by content and author.
        try:
            channel = await self.fetch_channel(int(pending["channel_id"]))
            started = datetime.fromisoformat(pending["created_utc"])
            matches = []
            async for message in channel.history(limit=100):
                images = [getattr(getattr(e, "image", None), "url", None)
                          for e in getattr(message, "embeds", [])]
                if (message.author.id == self.client.user.id and
                    message.content == pending["content"] and
                    (not pending.get("embed_url") or pending["embed_url"] in images) and
                    message.created_at >= started - timedelta(seconds=10)):
                    matches.append(message)
            if len(matches) == 1:
                step = next(s for s in plan.steps if s.key == key)
                self._record_message(step, matches[0], pending["content"])
                job["pending"] = None
                job["cursor"] += 1
                self.save_job(job)
                return True
        except (discord.HTTPException, KeyError, StopIteration, ValueError) as exc:
            LOGGER.warning("Could not reconcile pending publication %s: %s", key, exc)
        job["status"] = "blocked"
        job["error"] = (f"A previous send of {key} has uncertain outcome. Inspect the destination for duplicates "
                        "and recover the message before retrying; the bot will not blindly repost it.")
        self.save_job(job)
        return False

    async def perform_step(self, document: dict[str, Any], step: Step, job: dict[str, Any]) -> None:
        assets, external = document.get("assets", {}), document.get("external_links", {})
        text = render_custom_emojis(
            render_tokens(step.content, self._url_map(), assets, external,
                          manual=job.get("manual_links", {})),
            job.get("emoji_markup", {}),
        )
        limit = document.get("settings", {}).get("message_character_limit", 1900)
        if utf16_length(text) > limit or utf16_length(text) > 2000:
            raise PublicationError(f"Rendered message {step.key} is over {limit} characters. Adjust the JSON blocks.")
        assert step.destination is not None
        # Check new links before any network mutation.
        prior = self.registry["messages"].get(step.key)
        if prior:
            channel = await self.fetch_channel(int(prior["channel_id"]))
            message = await channel.fetch_message(int(prior["message_id"]))
            if message.author.id != self.client.user.id:
                raise PublicationError(f"Message {step.key} is no longer owned by the bot")
            known_hash = prior.get("hash")
            live_hash = hashlib.sha256(message.content.encode("utf-8")).hexdigest()
            if known_hash and live_hash != known_hash:
                raise PublicationError(
                    f"Message {step.key} was changed outside this publisher; refusing to overwrite it")
            if step.embed_url:
                actual_embed_images = [getattr(getattr(e, "image", None), "url", None)
                                       for e in getattr(message, "embeds", [])]
                if step.embed_url not in actual_embed_images:
                    raise PublicationError(
                        f"Message {step.key} lost its embedded header image; "
                        "use the controlled rebuild procedure.")
            if message.content != text:
                # Write-once publication: links must be resolved before sending.
                # Do not change prior messages to insert links or update text.
                raise PublicationError(
                    f"Message {step.key} is already published with different content. "
                    "Refusing to edit or duplicate it. Review the published message and "
                    "use an explicitly planned replacement workflow if a correction is required.")
            job["unchanged_count"] += 1
            self._record_message(step, message, text)
            return
        channel, created_message = await self.resolve_destination(document, step, text, job)
        if created_message is not None:
            job["success_count"] += 1
            return
        job["pending"] = {"key": step.key, "operation": "send", "destination": step.destination,
                          "channel_id": str(channel.id), "content": text,
                          "embed_url": step.embed_url, "created_utc": timestamp()}
        self.save_job(job)
        options: dict[str, Any] = {"allowed_mentions": discord.AllowedMentions.none()}
        if step.embed_url:
            hero = discord.Embed()
            hero.set_image(url=step.embed_url)
            options["embed"] = hero
        message = await send_with_rate_limit_retry(lambda: channel.send(text, **options))
        self._record_message(step, message, text)
        job["pending"] = None
        job["success_count"] += 1
        self.save_job(job)

    async def run_job(self, job_id: str) -> None:
        async with self.lock:
            self.active_job_id = job_id
            self.pause_flag = False
            try:
                job = self.load_job(job_id)
                document, plan = self.validate_job_document(job)
                resuming_checkpoint = self.forum_yagpdb_pause(job, document, plan)
                footer_keys: dict[str, set[str]] = {}
                if (job.get("publication_phase", "all") == "all" and
                        document.get("settings", {}).get("finish_documents_as_you_go")):
                    problems = footer_order_issues(document, plan.steps[int(job.get("cursor", 0)):], self.registry)
                    if problems:
                        raise PublicationError("Unsafe saved footer order. Use /publish_repair_footers instead of resuming: " + "; ".join(problems[:5]))
                    # Recompute expected keys from the source, not from the
                    # saved cursor, so even a missing footer in an old frozen
                    # plan cannot silently pass a channel boundary.
                    target_keys = selected_destinations(document, job.get("channel_selector", ""))
                    expected = compile_plan(document, known_anchors=set(self.registry["anchors"]),
                                            known_manual=set(self.registry["manual_links"]), verify_links=False)
                    for item in expected.steps:
                        if (item.kind == "send" and item.stage == "footers" and item.destination in target_keys
                                and (not job.get("rebuild_resources") or item.resource in job["rebuild_resources"])):
                            footer_keys.setdefault(item.resource, set()).add(item.key)
                    previous = plan.steps[:int(job.get("cursor", 0))]
                    for done in previous:
                        if done.kind == "pause" and done.key.startswith("channel-boundary-"):
                            if footer_keys.get(done.resource, set()) - set(self.registry["messages"]):
                                raise PublicationError("A prior channel pause left a footer unfinished. Use /publish_repair_footers.")
                    remaining_keys = {x.key for x in plan.steps[int(job.get("cursor", 0)):] if x.kind == "send"}
                    absent = set().union(*footer_keys.values()) - set(self.registry["messages"]) - remaining_keys
                    if absent:
                        raise PublicationError("Saved plan omits required footer messages. Use /publish_repair_footers: " + ", ".join(sorted(absent)[:5]))
                job["current_step"] = None
                if job.get("cursor", 0) == 0 and not job.get("continuation"):
                    _, full = self.prepare_plan(document,
                         channel=job.get("channel_selector", ""),
                         phase=job.get("publication_phase", "all"))
                    targets = selected_destinations(document, job.get("channel_selector", ""))
                    resources = {r["id"] for r in document.get("resources", [])
                                 if isinstance(r, dict) and r.get("destination") in targets
                                 and isinstance(r.get("id"), str)}
                    stages = {"all": {"substantive", "indexes", "footers", "master"},
                              "content": {"substantive"},
                              "navigation": {"indexes", "footers"},
                              "master": {"master"}}[job.get("publication_phase", "all")]
                    problems = self.validate_registry_structure(plan, full,
                                                                 selected_resources=resources,
                                                                 selected_stages=stages, document=document)
                    problems += await self.assess_destinations(document, plan)
                    if problems:
                        raise PublicationError("Preflight failed: " + "; ".join(problems[:8]))
                if job.get("cursor", 0) == 0 and job.get("continuation"):
                    problems = await self.assess_destinations(document, plan)
                    if problems:
                        raise PublicationError("Preflight failed: " + "; ".join(problems[:8]))
                self.initialize_progress_exports(job)
                if not await self._recover_pending(job, plan, document):
                    await self.notify_stop(job, "blocked")
                    return
                # Older saved jobs contain the original, underestimated index
                # pages. Only migrate unsent pages after uncertain sends have
                # been reconciled. Keep the same job ID and cursor.
                if job.get("pending"):
                    raise PublicationError("Cannot repair index pages with an unresolved pending send")
                if (document.get("settings", {}).get("dependency_order") or
                        document.get("settings", {}).get("reserve_forum_posts")):
                    refreshed, changes = plan, []
                else:
                    refreshed, changes = refresh_unsent_index_pages(
                        document, plan, int(job.get("cursor", 0)), self.registry)
                if changes:
                    if (job.get("publication_phase", "all") == "all" and
                            document.get("settings", {}).get("finish_documents_as_you_go")):
                        problems = footer_order_issues(document, refreshed.steps[int(job.get("cursor", 0)):], self.registry)
                        if problems:
                            raise PublicationError("Unsafe index repair: " + "; ".join(problems[:5]))
                    backup = ROOT / "backups" / f"index-repair-{job_id}-{uuid4().hex[:12]}"
                    backup.mkdir(parents=True, exist_ok=False)
                    write_json(backup / "original-job.json", self.load_job(job_id))
                    job["plan_steps"] = [s.as_dict() for s in refreshed.steps]
                    job["plan_sha256"] = fingerprint({"steps": job["plan_steps"]})
                    job["step_count"] = len(refreshed.steps)
                    job["message_count"] = refreshed.message_count
                    self.save_job(job)
                    plan = refreshed
                    LOGGER.info("Repaired unsent index pages for %s: %s; backup: %s", job_id, "; ".join(changes), backup)
                missing = [key for key in job.get("required_bindings", [])
                           if key not in job.get("manual_links", {}) or
                           job["manual_links"][key] != self.registry["manual_links"].get(key)]
                if missing:
                    job["status"] = "paused"
                    job["pause_reason"] = "Register required manual links with /publish_bind: " + ", ".join(missing)
                    self.save_job(job)
                    await self.notify_stop(job, "checkpoint")
                    return
                # All resume checks, including manual bindings and pending-send
                # recovery, passed. Remove the old ping before sending new content.
                if resuming_checkpoint is not None:
                    await self.cleanup_checkpoint_notice(job, resuming_checkpoint)
                job["status"] = "running"
                job["error"] = None
                job["pause_reason"] = None
                job["required_bindings"] = []
                self.save_job(job)
                completion_points = progress_completion_points(plan, job.get("publication_phase", "all"))
                attempted_exports: set[str] = set()
                await self.export_completed_resources(job, document, completion_points, footer_keys, attempted_exports)
                while job["cursor"] < len(plan.steps):
                    step = plan.steps[job["cursor"]]
                    job["current_step"] = {"key": step.key, "resource": step.resource,
                                           "destination": step.destination, "stage": step.stage}
                    # Persist the exact active step before a Discord API call;
                    # it is then available in a failure notification or restart.
                    self.save_job(job)
                    if self.pause_flag:
                        job["status"] = "paused"
                        job["pause_reason"] = "Paused by an administrator. Use /publish_resume to continue."
                        self.save_job(job)
                        await self.notify_stop(job, "paused", step)
                        return
                    if step.kind == "pause":
                        if step.key.startswith("channel-boundary-"):
                            missing_footer = footer_keys.get(step.resource, set()) - set(self.registry["messages"])
                            if missing_footer:
                                raise PublicationError("Cannot finish this channel: footer messages are missing. Use /publish_repair_footers.")
                        job["cursor"] += 1
                        job["status"] = "paused"
                        job["pause_reason"] = step.notice
                        job["required_bindings"] = step.bindings
                        self.save_job(job)
                        await self.notify_stop(job, "paused" if step.key.startswith(("channel-boundary-", "yagpdb-entry-")) else "checkpoint", step)
                        return
                    await self.perform_step(document, step, job)
                    job["cursor"] += 1
                    self.save_job(job)
                    await self.export_completed_resources(job, document, completion_points, footer_keys, attempted_exports)
                    await asyncio.sleep(float(document.get("settings", {}).get("message_delay_seconds", 3)))
                missing_footer = set().union(*footer_keys.values()) - set(self.registry["messages"])
                if missing_footer:
                    raise PublicationError("Cannot mark publication complete: missing footer messages. Use /publish_repair_footers.")
                job["status"] = "completed"
                job["current_step"] = None
                self.save_job(job)
                await self.export_completed_resources(job, document, completion_points, footer_keys, attempted_exports)
                await self.notify_stop(job, "completed")
            except asyncio.CancelledError:
                job = self.load_job(job_id)
                job["status"] = "paused"
                job["pause_reason"] = "Bot stopped/restarted during deployment; use /publish_resume"
                self.save_job(job)
                raise
            except Exception as exc:
                LOGGER.exception("Publication job %s failed", job_id)
                job = self.load_job(job_id)
                job["status"] = "blocked" if job.get("pending") else "error"
                job["error"] = f"{type(exc).__name__}: {exc}"
                self.save_job(job)
                info = job.get("current_step")
                failed_step = (Step(kind="send", key=info["key"], stage=info["stage"],
                                    resource=info.get("resource"), destination=info.get("destination"))
                               if isinstance(info, dict) else None)
                await self.notify_stop(job, job["status"], failed_step)
            finally:
                self.active_job_id = None
                self.task = None

    async def bind_manual_link(self, job: dict[str, Any], key: str, message_url: str) -> None:
        if self.resetting or job.get("status") != "paused" or key not in job.get("required_bindings", []):
            raise PublicationError("Bind manual links only at their paused checkpoint")
        target = parse_message_url(message_url, self.guild_id)
        retired = job.get("retired_manual_links", {})
        if key in retired or key in job.get("renew_manual_keys", []):
            if target in {parse_message_url(url, self.guild_id) for url in retired.values()}:
                raise PublicationError("That message link belongs to the old publication. Post a new YAGPDB message and bind its actual link.")
            channel = await self.fetch_channel(target[0])
            await channel.fetch_message(target[1])
        # The live lookup above yielded to other tasks. Do not write into a
        # superseded job or a checkpoint which has meanwhile been resumed.
        current = self.load_job(job["job_id"])
        if (self.resetting or self.lock.locked() or current.get("status") != "paused" or
                current.get("cursor") != job.get("cursor") or key not in current.get("required_bindings", [])):
            raise PublicationError("The publication checkpoint changed; run /publish_status and retry")
        current.setdefault("manual_links", {})[key] = message_url.strip()
        self.save_job(current)
        self.registry["manual_links"][key] = message_url.strip()
        self.persist_registry()

    def start_job(self, job_id: str) -> None:
        if self.resetting:
            raise PublicationError("Cannot start a publication job during a state reset")
        if self.task is not None and not self.task.done():
            raise PublicationError(f"Another job is already running: {self.active_job_id}")
        self.task = asyncio.create_task(self.run_job(job_id), name=f"rosehaven-publish-{job_id}")

    async def check_redo_references(self, removed_keys: set[str], removed_anchors: set[str],
                                    *, invalidated_manual: set[str] | None = None,
                                    retained_forums: set[str] | None = None) -> None:
        """Refuse to strand previously published links to the old forum post.

        Existing published messages remain immutable. Scan archived job sources
        when possible, and verify unresolved records against live message text.
        """
        removed_messages = {(str(self.registry["messages"][k]["channel_id"]),
                             str(self.registry["messages"][k]["message_id"])) for k in removed_keys}
        removed_channels = {c for c, _ in removed_messages}
        removed_forums = {str(v.get("thread_id")) for v in self.registry["destinations"].values()
                          if str(v.get("thread_id")) in removed_channels} - (retained_forums or set())
        invalidated_manual = invalidated_manual or set()
        # Old external/manual target IDs are also retiring, even when the
        # checkpoint was in a fixed channel and the target isn't Rosy's message.
        for key in invalidated_manual:
            value = self.registry["manual_links"].get(key)
            if value:
                cid, mid = parse_message_url(value, self.guild_id)
                removed_messages.add((str(cid), str(mid)))
        other = {k: v for k, v in self.registry["messages"].items() if k not in removed_keys}
        verified: set[str] = set()
        references: list[str] = []
        url_map = self._url_map()
        jumps = re.compile(r"https://(?:(?:ptb|canary|www)\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)(?:/(\d+))?", re.I)
        def contains_reference(text: str) -> bool:
            for guild, channel, message in jumps.findall(text):
                if guild == str(self.guild_id) and (channel in removed_forums or (channel, message) in removed_messages):
                    return True
            return any(f"<#{tid}>" in text for tid in removed_forums)
        # The references stored with each published message are authoritative
        # even if its historical source can no longer be rendered.
        for key, rec in other.items():
            if (removed_anchors.intersection(rec.get("references") or []) or
                    invalidated_manual.intersection(rec.get("manual_references") or [])):
                references.append(key)
        for key, value in self.registry["manual_links"].items():
            if key not in invalidated_manual and isinstance(value, str) and contains_reference(value):
                references.append(f"manual link {key}")
        if references:
            raise PublicationError("Earlier published records link to a replacement target: " + ", ".join(references[:8]) +
                                   ". Choose an earlier restart point; no records were changed.")
        # Match source content to the persisted hash, not merely a reused key.
        for path in JOBS.glob("*.manifest.json"):
            try:
                doc = read_json(path)
                old_job = self.load_job(path.name.split(".")[0])
                steps = [Step(**step) for step in old_job.get("plan_steps", [])]
                # Completed continuation jobs have a full manifest but only a
                # suffix in their frozen execution plan. Hash-match earlier
                # source too, so a staff-only rebuild need not fetch hundreds
                # of unrelated messages when the saved source is authoritative.
                canonical = compile_plan(doc, known_anchors=set(url_map),
                                         known_manual=set(old_job.get("manual_links", {})), verify_links=False)
                if not canonical.issues:
                    steps.extend(canonical.steps)
                for step in steps:
                    rec = other.get(step.key)
                    if rec is None or step.key in verified or step.kind != "send":
                        continue
                    try:
                        rendered = render_custom_emojis(render_tokens(step.content, url_map,
                            doc.get("assets", {}), doc.get("external_links", {}),
                            manual=old_job.get("manual_links", {})), old_job.get("emoji_markup", {}))
                    except PublicationError:
                        continue
                    if hashlib.sha256(rendered.encode("utf-8")).hexdigest() != rec.get("hash"):
                        continue
                    verified.add(step.key)
                    if contains_reference(rendered) or any(kind == "manual" and key in invalidated_manual
                                                          for kind, key in TEMPLATE.findall(step.content)):
                        references.append(step.key)
            except (OSError, ValueError, KeyError, TypeError):
                LOGGER.warning("Could not inspect saved source %s for redo links", path.name)
        # A legacy registry may lack the matching job source. Check actual
        # messages rather than assume a missing source means no dependency.
        for key, rec in other.items():
            if key in verified:
                continue
            channel = await self.fetch_channel(int(rec["channel_id"]))
            try:
                message = await channel.fetch_message(int(rec["message_id"]))
            except discord.NotFound:
                raise PublicationError(f"Cannot verify prior publication message {key}; its live message is missing")
            if contains_reference(message.content):
                references.append(key)
        if references:
            raise PublicationError("Other published messages already link to this post: " + ", ".join(references[:8]) +
                                   ". A link-preserving migration is required; no records were changed.")

    async def prepare_redo(self, job: dict[str, Any], document: dict[str, Any], channel: str,
                           *, confirm: bool, requester_id: int, notify_channel_id: int) -> tuple[dict[str, Any] | None, str]:
        """Prepare and optionally commit a replacement of the last dedicated forum post."""
        if self.resetting or self.lock.locked() or self.channels_lock.locked() or (self.task and not self.task.done()):
            raise PublicationError("Pause the running publisher and wait until it has stopped before redoing a destination")
        self.resetting = True
        try:
            if job.get("pending"):
                raise PublicationError("Reconcile the uncertain send before redoing a destination")
            if job.get("status") not in ("paused", "error", "blocked", "completed", "ready", "running"):
                raise PublicationError(f"Job {job['job_id']} cannot be redone in status {job.get('status')}")
            for path in JOBS.glob("*.json"):
                if path.name.endswith(".manifest.json"):
                    continue
                saved = read_json(path)
                if saved.get("pending"):
                    raise PublicationError(f"Job {saved.get('job_id')} has an uncertain send; reconcile it first")
            previous = read_json(self.manifest_path(job["job_id"]))
            if fingerprint(previous) != job.get("manifest_sha256"):
                raise PublicationError("The original saved manifest changed")
            if str(document.get("guild_id")) != str(self.guild_id):
                raise PublicationError("JSON guild_id mismatch")
            candidates = [v for v in self.registry["messages"].values() if v.get("stage") == "substantive"]
            if not candidates:
                raise PublicationError("No published substantive destination exists to redo")
            last = max(candidates, key=lambda v: int(v["message_id"]))
            destination, resource = last.get("destination"), last.get("resource")
            if not destination or not resource:
                raise PublicationError("Could not identify the last published resource")
            if channel.strip() and selected_destinations(document, channel) != {destination}:
                raise PublicationError(f"Only the most recent substantive destination can be redone safely: {destination}")
            matches = [r for r in document.get("resources", []) if r.get("destination") == destination]
            if any(v.get("destination") == destination and v.get("resource") != resource
                   for v in self.registry["messages"].values()):
                raise PublicationError("The destination also contains another published resource; refusing to clear its mapping")
            if len(matches) != 1 or matches[0].get("id") != resource:
                raise PublicationError("Redo currently supports a destination with one dedicated forum resource")
            dest = document["destinations"][destination]
            if dest.get("type") not in ("forum", "auto") or dest.get("thread_id"):
                raise PublicationError("Redo requires a bot-created forum post, not a text channel or fixed thread")
            if any(b.get("type") == "pause" and b.get("binds") for b in matches[0].get("blocks", [])):
                raise PublicationError("Redo of a resource with manually bound link keys requires a separate link migration")
            old_resource = next((r for r in previous.get("resources", []) if r.get("id") == resource), None)
            if not old_resource or any(b.get("type") == "pause" and b.get("binds") for b in old_resource.get("blocks", [])):
                raise PublicationError("The original resource has unknown or manually bound links; refusing an unsafe redo")
            reg_key = f"{destination}::{resource}" if dest.get("forum_per_resource") else destination
            forum_reg = self.registry["destinations"].get(reg_key)
            if not forum_reg:
                raise PublicationError("The existing forum post has no saved destination association")
            parent = str(dest.get("forum_id") or dest.get("channel_id"))
            if str(forum_reg.get("forum_id")) != parent:
                raise PublicationError("The forum parent changed; refusing to create a replacement elsewhere")
            forum = await self.fetch_channel(int(parent))
            old_thread = await self.fetch_channel(int(forum_reg["thread_id"]))
            if not isinstance(forum, discord.ForumChannel) or not isinstance(old_thread, discord.Thread) or old_thread.parent_id != forum.id:
                raise PublicationError("The original forum post or its parent is inaccessible")
            if any(str(v.get("channel_id")) != str(old_thread.id) for v in self.registry["messages"].values()
                   if v.get("destination") == destination and v.get("resource") == resource):
                raise PublicationError("The registered resource spans more than one thread; manual review required")
            # If the uploaded JSON is untagged, reuse the old post's existing tags.
            if not dest.get("create_thread", {}).get("tag_ids") and old_thread.applied_tags:
                dest.setdefault("create_thread", {})["tag_ids"] = [str(t.id) for t in old_thread.applied_tags]
            reduced, keys, anchors = redo_registry(self.registry, destination, resource)
            await self.check_redo_references(keys, anchors)
            merged, plan = build_redo_continuation(document, previous, reduced, destination, resource,
                       channel=job.get("channel_selector", ""), phase=job.get("publication_phase", "all"))
            mode = job.get("publication_mode", "manifest")
            plan = await self.pace_plan(merged, plan, mode, registry=reduced)
            problems = await self.assess_destinations(merged, plan)
            emojis, emoji_issues = await self.resolve_custom_emojis(plan)
            problems += emoji_issues
            if problems:
                raise PublicationError("Redo preflight failed: " + "; ".join(problems[:8]))
            old_url = f"https://discord.com/channels/{self.guild_id}/{old_thread.id}"
            redo_count = sum(s.kind == "send" and s.resource == resource for s in plan.steps)
            report = (f"Destination `{destination}` / resource `{resource}`; {redo_count} replacement messages, "
                      f"{plan.message_count - redo_count} remaining messages from the original selection. "
                      f"The old post is preserved: {old_url}. "
                      "Previously published messages outside this destination will not be replayed.")
            if not confirm:
                return None, report
            # No network mutation occurs in this transaction. The journal lets
            # startup restore the old state if the process dies before commit.
            backup = ROOT / "backups" / f"redo-{resource}-{uuid4().hex[:12]}"
            backup.mkdir(parents=True, exist_ok=False)
            write_json(backup / "published-links.json", self.registry)
            write_json(backup / "original-job.json", job)
            write_json(backup / "original-manifest.json", previous)
            new_job = self.make_job(merged, plan, channel=job.get("channel_selector", ""),
                        phase=job.get("publication_phase", "all"), mode=mode, emoji_markup=emojis,
                        notify_user_id=requester_id, notify_channel_id=notify_channel_id,
                        initial_status="redo_preparing", continuation=True)
            write_json(REDO_JOURNAL, {"backup": str(backup), "new_job_id": new_job["job_id"]})
            try:
                self.registry = reduced
                self.persist_registry()
                job["status"] = "superseded"
                job["superseded_by"] = new_job["job_id"]
                self.save_job(job)
                new_job["status"] = "ready"
                new_job["redo_resource"] = resource
                new_job["redo_old_thread"] = old_url
                new_job["redo_backup"] = str(backup)
                self.save_job(new_job)
                REDO_JOURNAL.unlink()
            except Exception:
                self.recover_redo_transaction()
                self.registry = self.load_registry()
                raise
            return new_job, report
        finally:
            self.resetting = False

    async def prepare_restart(self, job: dict[str, Any], document: dict[str, Any], point: str,
                              position: str, mode: str, *, confirm: bool,
                              requester_id: int, notify_channel_id: int, selective: bool = False,
                              repair_hero: bool = False) -> tuple[dict[str, Any] | None, str]:
        """Rebuild a full-job suffix or a selected dependency closure.

        This is a local transaction, not a remote delete operation. Old forum
        threads remain in Discord until an administrator verifies replacements.
        Direct-channel/fixed-thread messages must already have been removed
        manually before confirmation, since we cannot replace those in place.
        """
        if self.resetting or self.lock.locked() or self.channels_lock.locked() or (self.task and not self.task.done()):
            raise PublicationError("Pause the running publisher and wait for it to stop before restarting")
        self.resetting = True
        try:
            statuses = {"paused", "error", "blocked", "completed", "ready", "running"}
            if job.get("status") not in statuses:
                raise PublicationError(f"Job is {job.get('status')}; select the current publication job")
            if selective and job.get("status") != "completed":
                raise PublicationError("Selective rebuild requires a completed source job. Finish or reconcile interrupted work first.")
            if not selective and (job.get("publication_phase", "all") != "all" or job.get("channel_selector", "").strip()):
                raise PublicationError("Restart from a point requires an original full (all destinations, phase:all) job")
            if str(job.get("guild_id")) != str(self.guild_id):
                raise PublicationError("Saved job belongs to another server")
            # A prior send with an unknown result cannot safely be discarded.
            other_jobs = []
            for path in JOBS.glob("*.json"):
                if path.name.endswith(".manifest.json"):
                    continue
                saved = read_json(path)
                if saved.get("pending"):
                    raise PublicationError(f"Job {saved.get('job_id')} has an uncertain send. Reconcile it first.")
                if (saved.get("job_id") != job["job_id"] and saved.get("status") in statuses - {"completed"}
                        and str(saved.get("guild_id")) == str(self.guild_id)):
                    other_jobs.append(saved)
            previous = read_json(self.manifest_path(job["job_id"]))
            if fingerprint(previous) != job.get("manifest_sha256"):
                raise PublicationError("Original saved manifest changed; refusing to restart")
            saved = job.get("plan_steps")
            if (not isinstance(saved, list) or len(saved) != job.get("step_count") or
                    fingerprint({"steps": saved}) != job.get("plan_sha256")):
                raise PublicationError("Restart requires an integrity-checked frozen publication plan")
            if not 0 <= int(job.get("cursor", 0)) <= len(saved):
                raise PublicationError("Invalid saved cursor")
            old_plan = Plan(steps=[Step(**x) for x in saved])
            if selective:
                merged, plan, reduced, keys, anchors, posts, suffix = build_rebuild_continuation(
                    document, previous, self.registry, old_plan, point)
            else:
                merged, plan, reduced, keys, anchors, posts, suffix = build_restart_continuation(
                    document, previous, self.registry, old_plan, point, position)
            invalidated_manual = restart_binding_keys(previous, merged, set(suffix))
            retired_manual = {k: self.registry["manual_links"][k] for k in invalidated_manual
                              if k in self.registry["manual_links"]}
            for key in invalidated_manual:
                old_value = job.get("manual_links", {}).get(key)
                if old_value and old_value != retired_manual.get(key):
                    raise PublicationError(f"Manual binding {key} differs between the source job and registry; reconcile before restarting")
            # Retrying a replacement before its checkpoint was reached must
            # not make the previously retired message eligible again.
            forbidden_manual = {k: v for k, v in job.get("retired_manual_links", {}).items()
                                if k in invalidated_manual}
            forbidden_manual.update(retired_manual)
            # Do not let a separate active job later publish a retired binding.
            # Existing jobs whose plan overlaps the suffix are handled below.
            # Supersede other unfinished jobs whose steps touch this suffix so
            # their stale plan cannot later repopulate the old thread mapping.
            conflicting = []
            for other in other_jobs:
                steps = other.get("plan_steps")
                if not isinstance(steps, list) or fingerprint({"steps": steps}) != other.get("plan_sha256"):
                    raise PublicationError(f"Unfinished job {other['job_id']} cannot be checked for overlap")
                if any(s.get("resource") in suffix for s in steps):
                    if selective:
                        raise PublicationError(f"Unfinished job {other['job_id']} overlaps selected documents; finish it first")
                    conflicting.append(other)
                elif invalidated_manual and (invalidated_manual.intersection(other.get("manual_links", {})) or
                        any(kind == "manual" and key in invalidated_manual
                            for st in steps for kind, key in TEMPLATE.findall(st.get("content", "")))):
                    raise PublicationError(f"Unfinished job {other['job_id']} uses a binding being retired; finish or supersede it first")
            old_destinations = previous["destinations"]
            rd = {r["id"]: r["destination"] for r in previous["resources"]}
            if previous.get("master_index"):
                rd["master_index"] = previous["master_index"]["destination"]
            # Verify that every removed forum mapping belongs to exactly the
            # expected resource(s), and all messages are in that mapped thread.
            registry_messages = self.registry["messages"]
            posts_by_thread = {str(rec["thread_id"]): (key, rec) for key, rec in posts.items()}
            if len(posts_by_thread) != len(posts):
                raise PublicationError("Multiple forum mappings point to the same replacement thread")
            old_post_lines = []
            fixed = []
            # Suffix restarts can retain unchanged reserved starters even when
            # their remaining body needs to be published again. Their threads
            # must not be archived, recreated or treated as retired forums.
            kept_starters = {k: rec for k, rec in reduced["messages"].items()
                             if rec.get("resource") in suffix}
            kept_forum_ids = set()
            kept_lines = []
            full_merged = compile_plan(merged, known_anchors=set(reduced["anchors"]),
                                       known_manual=set(reduced["manual_links"]), verify_links=False)
            if full_merged.issues:
                raise PublicationError("Restart manifest invalid: " + "; ".join(full_merged.issues[:8]))
            merged_sends = {st.key: st for st in full_merged.steps if st.kind == "send"}
            kept_steps = {}
            hero_issues = {}
            for key, rec in kept_starters.items():
                rid, dk = rec["resource"], rec["destination"]
                dest = old_destinations[dk]
                rk = dk + (f"::{rid}" if dest.get("forum_per_resource") else "")
                mapping = reduced["destinations"].get(rk)
                if not mapping or str(mapping.get("thread_id")) != str(rec["channel_id"]):
                    raise PublicationError(f"Reserved starter {key} has no valid forum mapping")
                forum = await self.fetch_channel(int(mapping["forum_id"]))
                thread = await self.fetch_channel(int(mapping["thread_id"]))
                if not isinstance(forum, discord.ForumChannel) or not isinstance(thread, discord.Thread) or thread.parent_id != forum.id:
                    raise PublicationError(f"Reserved forum {key} has moved; cannot retain it")
                message = await thread.fetch_message(int(rec["message_id"]))
                st = merged_sends.get(key)
                if not st or message.author.id != self.client.user.id or hashlib.sha256(message.content.encode("utf-8")).hexdigest() != rec.get("hash"):
                    raise PublicationError(f"Reserved starter {key} has changed or is no longer bot-owned")
                if st.embed_url and not hero_image_matches(message, st.embed_url):
                    # The text and message ID are verified. A missing visual
                    # embed alone cannot invalidate links to this opener.
                    hero_issues[key] = (thread, rec, st.embed_url)
                # Preserve actual forum tags for retained posts, too.
                d = merged["destinations"][dk]
                if d.get("forum_per_resource"):
                    r = next(x for x in merged["resources"] if x["id"] == rid)
                    if "forum_tag_ids" not in r and not d.get("create_thread", {}).get("tag_ids"):
                        r["forum_tag_ids"] = [str(t.id) for t in thread.applied_tags]
                elif not d.get("create_thread", {}).get("tag_ids") and thread.applied_tags:
                    d.setdefault("create_thread", {})["tag_ids"] = [str(t.id) for t in thread.applied_tags]
                kept_forum_ids.add(str(thread.id))
                kept_lines.append(f"{key}: {rec['url']} (keep starter and thread)")
                kept_steps[key] = (st, message.content)
            for key in sorted(keys, key=lambda k: int(registry_messages[k]["message_id"])):
                rec = registry_messages[key]
                rid, dest_key = rec.get("resource"), rec.get("destination")
                if rd.get(rid) != dest_key:
                    raise PublicationError(f"Unexpected destination for saved message {key}")
                dest = old_destinations[dest_key]
                cid = str(rec["channel_id"])
                expected_map = f"{dest_key}::{rid}" if dest.get("forum_per_resource") else dest_key
                if cid in posts_by_thread:
                    mapped_key, record = posts_by_thread[cid]
                    parent = str(dest.get("forum_id") or dest.get("channel_id"))
                    if mapped_key != expected_map or parent != str(record.get("forum_id")) or dest.get("thread_id"):
                        raise PublicationError(f"Forum mapping for {key} does not match its original destination")
                else:
                    direct_id = str(dest.get("thread_id") or dest.get("channel_id") or "")
                    if cid in kept_forum_ids:
                        mapping = reduced["destinations"].get(expected_map)
                        if not mapping or str(mapping.get("thread_id")) != cid:
                            raise PublicationError(f"Cannot verify reserved forum reply {key}")
                    elif direct_id != cid:
                        raise PublicationError(f"Cannot verify fixed destination or forum mapping for {key}")
                    fixed.append((key, rec))
            # Do not clear an orphaned forum association without knowing what
            # it contains. An interrupted create must be reconciled separately.
            for rid in suffix:
                dest_key = rd[rid]
                dest = old_destinations[dest_key]
                reg_key = f"{dest_key}::{rid}" if dest.get("forum_per_resource") else dest_key
                if reg_key in self.registry["destinations"] and reg_key not in posts:
                    retained_tid = str(self.registry["destinations"][reg_key].get("thread_id"))
                    if not any(str(v.get("channel_id")) == retained_tid for v in reduced["messages"].values()):
                        raise PublicationError(f"Unexpected existing forum association {reg_key}; reconcile it first")
            for reg_key, record in posts.items():
                tid = int(record["thread_id"])
                forum = await self.fetch_channel(int(record["forum_id"]))
                if not isinstance(forum, discord.ForumChannel):
                    raise PublicationError(f"Recorded parent of {reg_key} is no longer a forum")
                dest_key = reg_key.split("::", 1)[0]
                try:
                    thread = await self.fetch_channel(tid)
                except discord.NotFound:
                    old_post_lines.append(f"{reg_key}: old post no longer exists ({tid})")
                    continue
                if not isinstance(thread, discord.Thread) or thread.parent_id != forum.id:
                    raise PublicationError(f"Original post {reg_key} is inaccessible or moved")
                d = merged["destinations"][dest_key]
                if selective and d.get("forum_per_resource"):
                    rid = reg_key.split("::", 1)[1]
                    r = next(x for x in merged["resources"] if x["id"] == rid)
                    if "forum_tag_ids" not in r and not d.get("create_thread", {}).get("tag_ids"):
                        r["forum_tag_ids"] = [str(t.id) for t in thread.applied_tags]
                elif not d.get("create_thread", {}).get("tag_ids") and thread.applied_tags:
                    d.setdefault("create_thread", {})["tag_ids"] = [str(t.id) for t in thread.applied_tags]
                old_post_lines.append(f"{reg_key}: https://discord.com/channels/{self.guild_id}/{tid}")
            # A fixed destination must not have retained bot messages posted
            # AFTER a removed message: appending would put content out of order.
            for key, rec in fixed:
                if any(str(v.get("channel_id")) == str(rec["channel_id"]) and
                       int(v["message_id"]) > int(rec["message_id"]) for v in reduced["messages"].values()):
                    raise PublicationError(f"Cannot append a replacement for {key} before a later retained message")
            if keys or retired_manual:
                await self.check_redo_references(keys, anchors, invalidated_manual=invalidated_manual,
                                                 retained_forums=kept_forum_ids)
            # Refuse replacement content that hardcodes a retired manual link.
            retired_targets = {parse_message_url(url, self.guild_id) for url in retired_manual.values()}
            for st in plan.steps:
                raw = st.content
                for kind, key in TEMPLATE.findall(raw):
                    if kind == "external":
                        raw += " " + merged.get("external_links", {}).get(key, "")
                    elif kind == "manual":
                        raw += " " + reduced["manual_links"].get(key, "")
                for match in re.finditer(r"https://(?:(?:ptb|canary|www)\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)/(\d+)", raw, re.I):
                    g, c, m = map(int, match.groups())
                    if g == self.guild_id and (c, m) in retired_targets:
                        raise PublicationError(f"{st.key} contains a literal retired manual link; use a manual binding token")
            # Verify the retained Discord targets the replacement will actually
            # link to. A registry is not proof that an admin has not deleted a
            # document since it was published. Deduplicate anchor aliases.
            dependencies = {key for step in plan.steps if step.kind == "send"
                            for kind, key in TEMPLATE.findall(step.content)
                            if kind == "url" and key in reduced["anchors"]}
            retained_targets = {(int(reduced["anchors"][key]["channel_id"]),
                                 int(reduced["anchors"][key]["message_id"])): key
                                for key in dependencies}
            for (cid, mid), key in retained_targets.items():
                try:
                    channel = await self.fetch_channel(cid)
                    message = await channel.fetch_message(mid)
                except discord.NotFound:
                    raise PublicationError(f"Earlier link target {key} no longer exists. Choose an earlier restart point.")
                if getattr(getattr(message, "author", None), "id", self.client.user.id) != self.client.user.id:
                    raise PublicationError(f"Earlier link target {key} is not owned by this bot")
            chosen_mode = job.get("publication_mode", "manifest") if mode == "inherit" else mode
            if chosen_mode not in PUBLICATION_MODES:
                raise PublicationError("Invalid publication mode")
            plan = await self.pace_plan(merged, plan, chosen_mode, registry=reduced)
            problems = await self.assess_destinations(merged, plan)
            emojis, emoji_issues = await self.resolve_custom_emojis(plan)
            problems += emoji_issues
            # Check unchanged reservation content against its newly compiled
            # aliases and the old registry. Do not repost or edit the starter.
            if kept_steps:
                starter_plan = Plan(steps=[st for st, _ in kept_steps.values()])
                starter_emojis, starter_issues = await self.resolve_custom_emojis(starter_plan)
                problems += starter_issues
                for key, (st, content) in kept_steps.items():
                    rendered = render_custom_emojis(render_tokens(st.content,
                        {k: v["url"] for k, v in reduced["anchors"].items()},
                        merged["assets"], merged["external_links"], manual=reduced["manual_links"]), starter_emojis)
                    if rendered != content:
                        problems.append(f"Reserved starter {key} would change; its existing link must be preserved")
            if problems:
                raise PublicationError("Restart preflight failed: " + "; ".join(problems[:8]))
            # A bound manual message located in a rebuilt fixed location or
            # retained forum must also be removed before appending new content.
            # Never require deletion of a manual target in an unrelated channel.
            cleanup_locations = {int(rec["channel_id"]) for _, rec in fixed} | {int(x) for x in kept_forum_ids}
            manual_cleanup = {k: parse_message_url(url, self.guild_id) for k, url in retired_manual.items()
                              if parse_message_url(url, self.guild_id)[0] in cleanup_locations}
            # Preview explains exactly which registered fixed-destination
            # messages must be removed. Confirm verifies absence, without
            # deleting anything or guessing whether an unrelated message is safe.
            report = [(f"Selective rebuild: {point}" if selective else f"Restart point: {suffix[0]} ({position} {point})"),
                      f"Mode: {chosen_mode}",
                      f"Retained registered messages: {len(reduced['messages'])}",
                      f"Registered messages to replace: {len(keys)}",
                      f"Registered forum posts to replace: {len(posts)}",
                      f"New planned messages: {plan.message_count}",
                      f"Early forum reservations (included in count): {sum(st.reservation for st in plan.steps)}",
                      f"Planned pauses: {sum(s.kind == 'pause' for s in plan.steps)}",
                      "Unfinished overlapping jobs to supersede: " + (", ".join(x["job_id"] for x in conflicting) or "none"),
                      "Old forum posts remain in Discord. Keep them until replacements are verified.",
                      "", "EARLY FORUM RESERVATIONS:", *([st.resource for st in plan.steps if st.reservation] or ["None"]),
                      "", "REPLACEMENT RESOURCE ORDER:", *dict.fromkeys(s.resource for s in plan.steps if not s.reservation and s.kind == "send"),
                      *(["Retired standalone master directory: cleanup only (integrated into Server Info)."]
                        if "master_index" in suffix and not merged.get("master_index") else []),
                      "", "OLD FORUM POSTS:", *(old_post_lines or ["None"])]
            report.extend(["", "RESERVED FORUM OPENERS TO KEEP (DO NOT DELETE OR ARCHIVE):",
                           *(kept_lines or ["None"]), "", "MANUAL BINDINGS TO RENEW:",
                           *([f"{k}: {retired_manual.get(k, '(not yet bound)')}" for k in sorted(invalidated_manual)] or ["None"]),
                           "Replacement checkpoints require fresh actual message links. Unrelated bindings are unchanged."])
            report.extend(["", "RETAINED OPENER HERO IMAGES:",
                           *([f"{key}: image absent, suppressed or different; {rec['url']}"
                              for key, (_, rec, _) in hero_issues.items()] or ["No missing hero images detected."]),
                           ("Confirmation will attempt to restore only these bot-owned starter embeds in place. "
                            "Message text, IDs, links and forum metadata will not change. Failed image restoration is a warning, not a restart blocker."
                            if repair_hero else "Missing hero images do not block restart. No messages will be edited. "
                            "To explicitly restore affected retained hero embeds, set repair_hero:True on /publish_restart.")])
            if selective:
                manual_steps = [s for s in plan.steps if s.kind == "pause" and not s.key.startswith(("channel-boundary-", "yagpdb-entry-"))]
                report.extend(["", "MANUAL CHECKPOINTS IN REBUILT DOCUMENTS:",
                    *( [f"{s.resource}: {s.notice}" for s in manual_steps] or ["None"] ),
                    "External bots and messages are not modified. If a rebuilt document contains a manual bot message or an external system stores its old IDs, update those references separately."])
            if fixed:
                report.extend(["", "FIXED CHANNEL/THREAD CLEANUP REQUIRED BEFORE CONFIRMATION:",
                               "Remove only the following old publisher messages manually, plus any obsolete YAGPDB messages associated with rebuilt sections. Keep the reserved starters listed above. Confirmation verifies the registered messages are absent. No message or channel is deleted by this command."])
                report.extend(f"{k}: https://discord.com/channels/{self.guild_id}/{v['channel_id']}/{v['message_id']}" for k, v in fixed)
            if manual_cleanup:
                report.extend(["", "OLD BOUND YAGPDB MESSAGES TO REMOVE BEFORE CONFIRMATION:",
                               *[f"{k}: {retired_manual[k]}" for k in sorted(manual_cleanup)]])
            summary = "\n".join(report)
            if not confirm:
                return None, summary
            for key, rec in fixed:
                channel = await self.fetch_channel(int(rec["channel_id"]))
                try:
                    await channel.fetch_message(int(rec["message_id"]))
                except discord.NotFound:
                    continue
                raise PublicationError(f"Old fixed-channel message still exists: {key}. Use the restart preview for the cleanup list. No registry records changed.")
            for key, (cid, mid) in manual_cleanup.items():
                channel = await self.fetch_channel(cid)
                try:
                    await channel.fetch_message(mid)
                except discord.NotFound:
                    continue
                raise PublicationError(f"Old bound YAGPDB message still exists: {key}. Follow the cleanup list. No registry records changed.")
            # Only an explicit repair option permits a remote edit. The
            # original message content and identity are rechecked before each
            # edit. We never change its text, delete it or create another.
            hero_results = []
            for key, (thread, rec, expected) in hero_issues.items():
                if not repair_hero:
                    hero_results.append(f"{key}: existing hero unavailable; retained without editing")
                    continue
                message = await thread.fetch_message(int(rec["message_id"]))
                if (message.author.id != self.client.user.id or
                        hashlib.sha256(message.content.encode("utf-8")).hexdigest() != rec.get("hash")):
                    raise PublicationError(f"Reserved starter {key} changed before hero repair; refusing to edit")
                if hero_image_matches(message, expected):
                    hero_results.append(f"{key}: hero already present; no edit needed")
                    continue
                try:
                    hero = discord.Embed()
                    hero.set_image(url=expected)
                    await send_with_rate_limit_retry(lambda: message.edit(embed=hero, suppress=False))
                except discord.NotFound:
                    raise PublicationError(f"Reserved starter {key} no longer exists; restart is unsafe")
                except Exception as exc:
                    LOGGER.warning("Retained hero repair failed for %s: %s", key, short_error(exc))
                    hero_results.append(f"{key}: hero repair failed ({short_error(exc)}); retaining existing message")
                # The edit might have succeeded despite an error response.
                # Re-fetch the actual message and preserve its ID and text.
                # A deleted/changed starter is still a blocking error.
                current = await thread.fetch_message(int(rec["message_id"]))
                if (current.author.id != self.client.user.id or
                        hashlib.sha256(current.content.encode("utf-8")).hexdigest() != rec.get("hash")):
                    raise PublicationError(f"Reserved starter {key} changed during hero repair")
                if hero_image_matches(current, expected):
                    hero_results.append(f"{key}: expected hero embed present after repair; original ID retained")
                else:
                    hero_results.append(f"{key}: hero not confirmed by Discord; original ID retained")
            if hero_results:
                summary += "\n\nHERO IMAGE RESULTS:\n" + "\n".join(hero_results)
            # Local commit with crash recovery. Never perform remote deletes.
            backup = ROOT / "backups" / f"restart-{suffix[0]}-{uuid4().hex[:12]}"
            backup.mkdir(parents=True, exist_ok=False)
            write_json(backup / "published-links.json", self.registry)
            write_json(backup / "original-job.json", job)
            write_json(backup / "original-manifest.json", previous)
            (backup / "restart-report.txt").write_text(summary, encoding="utf-8")
            for other in conflicting:
                write_json(backup / f"job-{other['job_id']}.json", other)
            new_job = self.make_job(merged, plan, phase="all", mode=chosen_mode,
                                    emoji_markup=emojis, notify_user_id=requester_id,
                                    notify_channel_id=notify_channel_id, initial_status="redo_preparing",
                                    continuation=True, manual_registry=reduced["manual_links"],
                                    retired_manual_links=forbidden_manual, renew_manual_keys=invalidated_manual)
            write_json(REDO_JOURNAL, {"backup": str(backup), "new_job_id": new_job["job_id"],
                                     "other_jobs": [x["job_id"] for x in conflicting]})
            try:
                self.registry = reduced
                self.persist_registry()
                for old in [job, *conflicting]:
                    old["status"] = "superseded"
                    old["superseded_by"] = new_job["job_id"]
                    self.save_job(old)
                new_job["status"] = "ready"
                new_job["restart_point"] = suffix[0]
                if selective:
                    new_job["rebuild_resources"] = list(suffix)
                    new_job["rebuild_selector"] = point
                new_job["restart_backup"] = str(backup)
                new_job["restart_old_forums"] = old_post_lines
                if hero_results:
                    new_job["restart_hero_results"] = hero_results
                self.save_job(new_job)
                REDO_JOURNAL.unlink()
            except Exception:
                self.recover_redo_transaction()
                self.registry = self.load_registry()
                raise
            return new_job, summary
        finally:
            self.resetting = False

    async def prepare_footer_repair(self, job: dict[str, Any], *, confirm: bool,
                                    requester_id: int, notify_channel_id: int) -> tuple[dict[str, Any] | None, str]:
        """Migrate a frozen job without touching existing Discord messages or anchors."""
        if self.resetting or self.lock.locked() or self.channels_lock.locked() or (self.task and not self.task.done()):
            raise PublicationError("Pause the publisher and wait for it to stop before repairing footers")
        self.resetting = True
        try:
            if job.get("status") not in ("paused", "error", "blocked", "completed", "ready", "running"):
                raise PublicationError(f"Job status {job.get('status')} cannot be repaired")
            for path in JOBS.glob("*.json"):
                if not path.name.endswith(".manifest.json") and read_json(path).get("pending"):
                    raise PublicationError("An uncertain send exists; reconcile it before repairing footers")
            previous = read_json(self.manifest_path(job["job_id"]))
            if fingerprint(previous) != job.get("manifest_sha256") or str(previous.get("guild_id")) != str(self.guild_id):
                raise PublicationError("Original saved manifest is invalid or has changed")
            saved = job.get("plan_steps")
            if (not isinstance(saved, list) or len(saved) != job.get("step_count") or
                    fingerprint({"steps": saved}) != job.get("plan_sha256")):
                raise PublicationError("A frozen, integrity-checked job is required for automatic footer repair")
            updated, plan, edits, repairs = build_footer_repair(previous, job, self.registry, [Step(**x) for x in saved])
            mode = job.get("publication_mode", "manifest")
            plan = await self.pace_plan(updated, plan, mode)
            problems = await self.assess_destinations(updated, plan)
            emojis, emoji_issues = await self.resolve_custom_emojis(plan)
            problems += emoji_issues
            if problems:
                raise PublicationError("Footer repair preflight failed: " + "; ".join(problems[:8]))
            repair_count = sum(s.kind == "send" and s.resource in repairs for s in plan.steps)
            report = (f"Existing documents with missing footers: {', '.join(repairs) or 'none'}. "
                      f"{repair_count} missing footer messages; {plan.message_count-repair_count} other remaining messages. "
                      f"Forward-navigation blocks corrected: {', '.join(edits) or 'none'}. "
                      "Existing messages, thread IDs, and anchors will be retained; no document will be recreated.")
            if not confirm:
                return None, report
            backup = ROOT / "backups" / f"footer-repair-{uuid4().hex[:12]}"
            backup.mkdir(parents=True, exist_ok=False)
            write_json(backup / "published-links.json", self.registry)
            write_json(backup / "original-job.json", job)
            write_json(backup / "original-manifest.json", previous)
            new_job = self.make_job(updated, plan, channel=job.get("channel_selector", ""),
                        phase="all", mode=mode, emoji_markup=emojis, notify_user_id=requester_id,
                        notify_channel_id=notify_channel_id, initial_status="redo_preparing", continuation=True)
            # Preserve any checkpoint bindings in the original job, even if
            # a binding has not been copied into the global registry yet.
            new_job["manual_links"].update(job.get("manual_links", {}))
            write_json(REDO_JOURNAL, {"backup": str(backup), "new_job_id": new_job["job_id"]})
            try:
                job["status"] = "superseded"
                job["superseded_by"] = new_job["job_id"]
                self.save_job(job)
                new_job["status"] = "ready"
                new_job["footer_repair_backup"] = str(backup)
                self.save_job(new_job)
                REDO_JOURNAL.unlink()
            except Exception:
                self.recover_redo_transaction()
                self.registry = self.load_registry()
                raise
            return new_job, report
        finally:
            self.resetting = False

    def links_export(self) -> dict[str, Any]:
        return {"schema_version": 1, "guild_id": str(self.guild_id),
                "exported_utc": timestamp(), "anchors": self.registry["anchors"],
                "manual_links": self.registry["manual_links"],
                "messages": self.registry["messages"],
                "created_forum_threads": self.registry["destinations"]}


def parse_channel_ops(document: dict[str, Any], guild_id: int) -> list[dict[str, Any]]:
    if str(document.get("guild_id")) != str(guild_id):
        raise PublicationError("Channel operation JSON guild_id mismatch")
    ops = document.get("channel_operations")
    if not isinstance(ops, list) or not ops:
        raise PublicationError("channel_operations must be a nonempty list")
    if len(ops) > 100:
        raise PublicationError("At most 100 channel operations per file")
    seen = set()
    for i, item in enumerate(ops):
        if not isinstance(item, dict):
            raise PublicationError(f"Operation {i} must be an object")
        action = item.get("action")
        if action not in ("create", "delete"):
            raise PublicationError(f"Operation {i}: action must be create or delete")
        if action == "create":
            if item.get("type") not in ("category", "text", "forum", "voice", "stage"):
                raise PublicationError(f"Operation {i}: invalid type")
            if not isinstance(item.get("name"), str) or not (1 <= len(item["name"]) <= 100):
                raise PublicationError(f"Operation {i}: name must be 1..100 characters")
            if item.get("category_id") is not None:
                snowflake(item["category_id"], "category_id")
            if "overwrites" in item:
                if not isinstance(item["overwrites"], list):
                    raise PublicationError(f"Operation {i}: overwrites must be a list")
        if action == "delete":
            snowflake(item.get("channel_id"), "channel_id")
            if not isinstance(item.get("expected_name"), str) or not item["expected_name"]:
                raise PublicationError(f"Operation {i}: expected_name is required")
            if item.get("confirm") != "DELETE":
                raise PublicationError(f"Operation {i}: deletion requires confirm: DELETE in JSON")
        opkey = item.get("id", f"op_{i}")
        if opkey in seen:
            raise PublicationError(f"Duplicate channel operation id {opkey}")
        seen.add(opkey)
    return ops


def choose_channel_ops(ops: list[dict[str, Any]], operation_id: str = "") -> list[tuple[int, dict[str, Any]]]:
    """Choose one operation without changing its original manifest position.

    Checkpoint identifiers must still use the full, unchanged JSON and original
    operation index, so switching between single-operation and batch mode is safe.
    """
    requested = operation_id.strip()
    if not requested:
        return list(enumerate(ops))
    selected = [(i, op) for i, op in enumerate(ops)
                if requested == str(op.get("id", f"op_{i}"))
                or (op["action"] == "delete" and requested == str(op["channel_id"]))]
    if not selected:
        available = ", ".join(str(op.get("id", f"op_{i}")) for i, op in enumerate(ops))
        raise PublicationError(f"No channel operation matches '{requested}'. Available IDs: {available}")
    if len(selected) != 1:
        raise PublicationError("Operation selector matches more than one entry; use its unique id")
    return selected


async def parse_overwrites(guild: discord.Guild, values: list[dict[str, Any]]) -> dict[Any, discord.PermissionOverwrite]:
    results = {}
    for target in values:
        if not isinstance(target, dict):
            raise PublicationError("Permission overwrite must be an object")
        target_id = int(snowflake(target.get("target_id"), "overwrite.target_id"))
        target_type = target.get("target_type")
        if target_type == "role":
            role = guild.get_role(target_id)
            if not role:
                raise PublicationError(f"Unknown overwrite role {target_id}")
            subject = role
        elif target_type == "member":
            subject = guild.get_member(target_id) or await guild.fetch_member(target_id)
        else:
            raise PublicationError("overwrite.target_type must be role or member")
        allow, deny = target.get("allow", []), target.get("deny", [])
        if not isinstance(allow, list) or not isinstance(deny, list):
            raise PublicationError("Permission flags must be lists")
        if any(not isinstance(x, str) for x in allow + deny):
            raise PublicationError("Permission flag values must be strings")
        if set(allow) & set(deny):
            raise PublicationError("A permission cannot be both allowed and denied")
        valid = set(discord.Permissions.VALID_FLAGS)
        if not set(allow + deny) <= valid:
            raise PublicationError(f"Unknown permission flag(s): {sorted(set(allow + deny) - valid)}")
        state = {name: None for name in valid}
        for name in allow:
            state[name] = True
        for name in deny:
            state[name] = False
        # Duplicate aliases in Permissions.VALID_FLAGS are normalized by discord.py.
        overwrite = discord.PermissionOverwrite()
        for name, enabled in state.items():
            if enabled is not None:
                setattr(overwrite, name, enabled)
        if subject in results:
            raise PublicationError(f"Duplicate permission overwrite target {target_id}")
        results[subject] = overwrite
    return results


async def channel_ops_preview(guild: discord.Guild, operations: list[dict[str, Any]]) -> str:
    lines = ["Channel structure changes (NO CHANGES MADE)", ""]
    for index, op in enumerate(operations, 1):
        if op["action"] == "create":
            lines.append(f"{index}. CREATE {op['type']} channel {op['name']!r} under {op.get('category_id') or '<root>'}")
        else:
            existing = guild.get_channel(int(op["channel_id"]))
            state = "MISSING" if existing is None else f"CURRENT NAME {existing.name!r}, TYPE {existing.type}"
            lines.append(f"{index}. DELETE {op['channel_id']}: expected {op['expected_name']!r}; {state} "
                         "(PERMANENT: channel messages and threads may be lost)")
    return "\n".join(lines) + "\n"


async def channel_ops_apply(client: discord.Client, guild: discord.Guild, operations: list[dict[str, Any]],
                            *, confirm_deletions: bool, max_ops: int,
                            published_channel_ids: set[int] | None = None) -> list[str]:
    logs = []
    for index, op in enumerate(operations[:max_ops], 1):
        try:
            if op["action"] == "delete":
                if not confirm_deletions:
                    logs.append(f"SKIPPED {index}: confirm_deletions must be true for deletion")
                    continue
                ch = await client.fetch_channel(int(op["channel_id"]))
                if ch.guild.id != guild.id:
                    raise PublicationError("Channel belongs to another server")
                if ch.id in (published_channel_ids or set()) and not op.get("allow_delete_published", False):
                    raise PublicationError("Channel hosts linked documentation; set allow_delete_published=true to acknowledge broken permalinks")
                if ch.name != op["expected_name"]:
                    raise PublicationError(f"name changed; currently {ch.name!r}")
                if "expected_type" in op and str(ch.type) != op["expected_type"]:
                    raise PublicationError("type changed; refusing deletion")
                if isinstance(ch, discord.CategoryChannel) and not op.get("allow_nonempty_category", False) and ch.channels:
                    raise PublicationError("nonempty category; set allow_nonempty_category=true to confirm")
                await ch.delete(reason="JSON channel operation (confirmed by administrator)")
                logs.append(f"OK DELETE {ch.name!r} ({ch.id})")
            else:
                category = None
                if op.get("category_id") is not None:
                    category = guild.get_channel(int(op["category_id"]))
                    if not isinstance(category, discord.CategoryChannel):
                        raise PublicationError("category_id must refer to an existing category")
                kwargs: dict[str, Any] = {"reason": "JSON channel creation by administrator"}
                if "overwrites" in op:
                    kwargs["overwrites"] = await parse_overwrites(guild, op["overwrites"])
                if op["type"] != "category":
                    kwargs["category"] = category
                for name in ("position", "topic", "nsfw", "slowmode_delay", "bitrate", "user_limit"):
                    if name in op:
                        kwargs[name] = op[name]
                if op["type"] == "category":
                    kwargs.pop("topic", None)
                    kwargs.pop("nsfw", None)
                    kwargs.pop("slowmode_delay", None)
                    kwargs.pop("bitrate", None)
                    kwargs.pop("user_limit", None)
                    ch = await guild.create_category(op["name"], **kwargs)
                elif op["type"] == "text":
                    kwargs.pop("bitrate", None)
                    kwargs.pop("user_limit", None)
                    ch = await guild.create_text_channel(op["name"], **kwargs)
                elif op["type"] == "forum":
                    kwargs.pop("bitrate", None)
                    kwargs.pop("user_limit", None)
                    if "tags" in op:
                        tags = []
                        for tag in op["tags"]:
                            if not isinstance(tag, dict) or not isinstance(tag.get("name"), str):
                                raise PublicationError("tags must contain objects with names")
                            emoji = tag.get("emoji")
                            tags.append(discord.ForumTag(name=tag["name"],
                                                         moderated=bool(tag.get("moderated", False)),
                                                         emoji=emoji))
                        kwargs["available_tags"] = tags
                    ch = await guild.create_forum(op["name"], **kwargs)
                elif op["type"] == "voice":
                    kwargs.pop("topic", None)
                    kwargs.pop("nsfw", None)
                    ch = await guild.create_voice_channel(op["name"], **kwargs)
                else:
                    kwargs.pop("topic", None)
                    kwargs.pop("nsfw", None)
                    kwargs.pop("slowmode_delay", None)
                    ch = await guild.create_stage_channel(op["name"], **kwargs)
                logs.append(f"OK CREATE {op['type']} {ch.name!r} -> channel_id {ch.id}")
        except Exception as exc:
            logs.append(f"FAIL {index}: {type(exc).__name__}: {exc}")
        await asyncio.sleep(1.5)
    return logs


# Guild configuration export. The raw REST responses preserve overwrites for
# uncached members, permission bits unknown to this discord.py version, and
# channel kinds which the library may not yet have a model for.
CHANNEL_TYPE_NAMES = {
    0: "text", 2: "voice", 4: "category", 5: "announcement",
    6: "store", 13: "stage", 14: "directory", 15: "forum", 16: "media",
}


def permission_names(bits: str | int) -> list[str]:
    return sorted(name for name, enabled in discord.Permissions(int(bits)) if enabled)


def build_server_structure(guild_id: int, guild_name: str, roles: list[dict[str, Any]],
                           channels: list[dict[str, Any]], *,
                           started_utc: str, cached_channel_ids: set[str]) -> dict[str, Any]:
    """Serialize the full guild-level configuration, not member/message data."""
    gid = str(guild_id)
    role_records = []
    role_names = {}
    warnings = []
    for raw in roles:
        role = dict(raw)
        rid = str(role['id'])
        if rid in role_names:
            raise PublicationError(f"Duplicate role ID returned: {rid}")
        role['id'] = rid
        role['permissions'] = str(role['permissions'])
        role['permission_names'] = permission_names(role['permissions'])
        role['mention'] = '@everyone' if rid == gid else f'<@&{rid}>'
        role_names[rid] = role['name']
        role_records.append(role)
    if gid not in role_names:
        raise PublicationError('Discord did not return the @everyone role; export refused.')
    role_records.sort(key=lambda r: (-int(r.get('position', 0)), int(r['id'])))
    records = {}
    for raw in channels:
        c = dict(raw)
        cid = str(c['id'])
        if cid in records:
            raise PublicationError(f'Duplicate channel ID returned: {cid}')
        if int(c.get('flags', 0) or 0) & (1 << 17):
            raise PublicationError(f'Discord returned obfuscated channel {cid}; check Rosy permissions.')
        if not c.get('name'):
            raise PublicationError(f'Channel {cid} has no name; export would be incomplete.')
        kind = int(c['type'])
        c.update(id=cid, guild_id=gid, type=kind,
                 type_name=CHANNEL_TYPE_NAMES.get(kind, f'unknown_{kind}'),
                 url=f'https://discord.com/channels/{gid}/{cid}',
                 parent_id=str(c['parent_id']) if c.get('parent_id') is not None else None)
        raw_overwrites = c.get('permission_overwrites')
        if raw_overwrites is None:
            warnings.append(f'Channel {cid} ({c["name"]}) did not return permission_overwrites; unavailable, not empty.')
            c['permission_overwrites'] = None
        else:
            overwrites = []
            for value in raw_overwrites:
                o = dict(value)
                oid, typ = str(o['id']), int(o['type'])
                o.update(id=oid, type=typ, allow=str(o['allow']), deny=str(o['deny']),
                         target_type={0: 'role', 1: 'member'}.get(typ, f'unknown_{typ}'))
                if typ == 0:
                    o['role_name'] = role_names.get(oid)
                    if oid not in role_names:
                        warnings.append(f'Channel {cid} has an overwrite for role {oid}, absent from the fetched roles.')
                o['allow_names'] = permission_names(o['allow'])
                o['deny_names'] = permission_names(o['deny'])
                overwrites.append(o)
            c['permission_overwrites'] = overwrites
        records[cid] = c
    if not records:
        raise PublicationError('Discord returned no guild channels; export refused.')
    missing = sorted(cached_channel_ids - set(records), key=int)
    if missing:
        warnings.append('Guild-channel IDs known to the gateway but absent from this REST snapshot: ' + ', '.join(missing))
    def sort_key(c):
        # Discord groups text-like channels above voice-like channels.
        return (1 if c['type'] in (2, 13) else 0, int(c.get('position', 0)), int(c['id']))
    categories = sorted((c for c in records.values() if c['type'] == 4),
                        key=lambda c: (int(c.get('position', 0)), int(c['id'])))
    children = {c['id']: [] for c in categories}
    uncategorized = []
    for c in records.values():
        if c['type'] == 4:
            continue
        parent = c['parent_id']
        if parent in children:
            children[parent].append(c)
        else:
            uncategorized.append(c)
            if parent is not None:
                warnings.append(f'Channel {c["id"]} has missing/non-category parent {parent}.')
        category = records.get(parent)
        c['category_name'] = category['name'] if parent in children else None
        def overwrite_signature(record):
            values = record.get('permission_overwrites')
            if values is None:
                return None
            return sorted((v['type'], v['id'], int(v['allow']), int(v['deny'])) for v in values)
        own = overwrite_signature(c)
        inherited = overwrite_signature(category) if parent in children else None
        c['permissions_synced'] = own == inherited if own is not None and inherited is not None else None
    uncategorized.sort(key=sort_key)
    ordered = list(uncategorized)
    for category in categories:
        group = sorted(children[category['id']], key=sort_key)
        category['child_channel_ids'] = [c['id'] for c in group]
        ordered.extend(group)
    assert len(ordered) + len(categories) == len(records)
    return {
        'format': 'rosehaven-server-structure-v1', 'schema_version': 1,
        'guild_id': gid, 'guild_name': guild_name,
        'started_utc': started_utc, 'captured_utc': timestamp(),
        'complete': not warnings, 'warnings': warnings,
        'scope': 'Guild channels and categories (including empty categories), all guild roles, and explicit role/member permission overwrites. Excludes threads/forum posts, member lists, message content and tokens.',
        'permission_note': 'Permissions and allow/deny are exact decimal-string bitfields. Names reflect the installed discord.py version. Actual member permissions also depend on all their roles, Administrator, ownership, member overwrites and implicit restrictions. Category URLs are identifiers/links, not guaranteed navigable destinations.',
        'counts': {'channels': len(ordered), 'categories': len(categories), 'roles': len(role_records),
                   'total_guild_channel_objects': len(records), 'uncategorized_channels': len(uncategorized),
                   'permission_overwrites': sum(len(c.get('permission_overwrites') or []) for c in records.values())},
        'categories': categories, 'channels': ordered, 'roles': role_records,
        'uncategorized_channel_ids': [c['id'] for c in uncategorized],
    }


async def collect_server_structure(client: discord.Client, guild: discord.Guild,
                                   requester_id: int) -> dict[str, Any]:
    """Read-only, rate-limited through discord.py's existing HTTP client."""
    started = timestamp()
    gid = guild.id
    roles = await client.http.get_roles(gid)
    by_id = {str(r['id']): int(r['permissions']) for r in roles}
    if str(gid) not in by_id:
        raise PublicationError('Discord did not return the @everyone role.')
    def is_admin(member_id, member):
        if int(member_id) == guild.owner_id:
            return True
        return bool(by_id[str(gid)] & 8 or any(by_id.get(str(rid), 0) & 8 for rid in member.get('roles', [])))
    # Check fresh roles/assignments; do not trust only cached bot permissions.
    requester = await client.http.get_member(gid, requester_id)
    if not is_admin(requester_id, requester):
        raise PublicationError('Only current server administrators may export this private configuration.')
    if client.user is None:
        raise PublicationError('Rosy is not ready; retry once connected.')
    bot_id = client.user.id
    bot_member = await client.http.get_member(gid, bot_id)
    if not is_admin(bot_id, bot_member):
        raise PublicationError('A complete export requires Rosy to have Administrator; otherwise Discord can omit hidden channels. No partial export was created.')
    channels = await client.http.get_all_guild_channels(gid)
    return build_server_structure(gid, guild.name, roles, channels,
                                  started_utc=started,
                                  cached_channel_ids={str(c.id) for c in guild.channels})


def register_rosehaven(client: discord.Client, guild_id: int) -> PublicationService:
    """Register commands on the already-configured bot's app_commands.CommandTree."""
    guild_id = int(guild_id)
    scope = discord.Object(id=guild_id)
    tree = client.tree
    service = PublicationService(client, guild_id)

    @tree.command(name="publish_preview", description="Preview JSON publication for one destination or the complete server.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(channel="Optional destination key or numeric Discord channel/forum/thread ID; blank means all",
                           phase="all: complete selection; content: messages only; navigation: indexes/footers; master: directory only",
                           mode="each_forum: after each forum post; yagpdb: before and at manual stops; manifest: original settings",
                           reserve="Reserve later forum starter links early; no placeholder messages or edits")
    async def publish_preview(interaction: discord.Interaction, file: discord.Attachment,
                              channel: str = "", phase: Literal["all", "content", "navigation", "master"] = "all",
                              mode: Literal["manifest", "each_forum", "yagpdb"] = "manifest",
                              reserve: bool | None = None):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            doc = await attachment_json(file)
            if str(doc.get("guild_id")) != str(guild_id):
                raise PublicationError("JSON guild_id mismatch")
            doc.setdefault("settings", {}).setdefault("dependency_order", True)
            if reserve is not None:
                doc["settings"]["reserve_forum_posts"] = reserve
            if doc["settings"].get("dependency_order") or doc["settings"].get("reserve_forum_posts"):
                doc["settings"].setdefault("finish_documents_as_you_go", True)
            if phase != "all" and mode != "manifest":
                raise PublicationError("Choose phase: all for the new publication modes")
            plan, full = service.prepare_plan(doc, channel=channel, phase=phase)
            plan = await service.pace_plan(doc, plan, mode)
            targets = selected_destinations(doc, channel)
            resources = {r["id"] for r in doc.get("resources", [])
                         if isinstance(r, dict) and r.get("destination") in targets
                         and isinstance(r.get("id"), str)}
            stages = {"all": {"substantive", "indexes", "footers", "master"},
                      "content": {"substantive"}, "navigation": {"indexes", "footers"},
                      "master": {"master"}}[phase]
            issues = await service.assess_destinations(doc, plan)
            _emoji_markup, emoji_issues = await service.resolve_custom_emojis(plan)
            issues.extend(emoji_issues)
            issues.extend(service.validate_registry_structure(plan, full,
                         selected_resources=resources, selected_stages=stages, document=doc))
            plan.issues.extend(issues)
            path = ROOT / f"preview-{uuid4().hex[:12]}.txt"
            actual_destinations = await service.describe_destinations(doc, plan)
            path.write_text(f"Channel: {channel or 'ALL'}\nPhase: {phase}\nMode: {mode}\nDestinations: {', '.join(sorted(targets))}\n"
                            + "\nACTUAL DISCORD DESTINATIONS (preview only):\n"
                            + "\n".join(actual_destinations) + "\n\n"
                            + plan.summary(), encoding="utf-8")
            await send_file_or_path(interaction, (
                f"**Preview only:** destination `{channel or 'ALL'}`, phase `{phase}`, mode `{mode}`; "
                f"{plan.message_count} messages ({sum(s.reservation for s in plan.steps)} early reservations), {len(plan.issues)} blocking issue(s), "
                f"{len(plan.warnings)} warning(s). No messages sent. See attached report."
            ), path)
        except Exception as exc:
            LOGGER.exception("Publish preview failed")
            await interaction.edit_original_response(content=f"Publish preview failed: {short_error(exc)}")

    @tree.command(name="publish", description="Publish one JSON destination or all; safe to resume after interruptions.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(channel="Optional destination key or numeric Discord channel/forum/thread ID; blank means all",
                           phase="all: complete selection; content: messages only; navigation: indexes/footers; master: directory only",
                           mode="each_forum: after each forum post; yagpdb: before and at manual stops; manifest: original settings",
                           reserve="Reserve later forum starter links early; no placeholder messages or edits")
    async def publish(interaction: discord.Interaction, file: discord.Attachment,
                      channel: str = "", phase: Literal["all", "content", "navigation", "master"] = "all",
                              mode: Literal["manifest", "each_forum", "yagpdb"] = "manifest",
                              reserve: bool | None = None):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if service.task is not None and not service.task.done():
                raise PublicationError(f"Publisher is already running job {service.active_job_id}")
            doc = await attachment_json(file)
            if str(doc.get("guild_id")) != str(guild_id):
                raise PublicationError("JSON guild_id mismatch")
            doc.setdefault("settings", {}).setdefault("dependency_order", True)
            if reserve is not None:
                doc["settings"]["reserve_forum_posts"] = reserve
            if doc["settings"].get("dependency_order") or doc["settings"].get("reserve_forum_posts"):
                doc["settings"].setdefault("finish_documents_as_you_go", True)
            if phase != "all" and mode != "manifest":
                raise PublicationError("Choose phase: all for the new publication modes")
            plan, full = service.prepare_plan(doc, channel=channel, phase=phase)
            # ROSY-PUBLISH-SAFETY: ask before reusing or overwriting earlier posts for this pass.
            import rosy_publish_safety
            if not await rosy_publish_safety.confirm_publish(service, interaction, doc, plan,
                    file_name=getattr(file, "filename", ""), channel=channel, phase=phase):
                return
            plan, full = service.prepare_plan(doc, channel=channel, phase=phase)
            plan = await service.pace_plan(doc, plan, mode)
            targets = selected_destinations(doc, channel)
            resources = {r["id"] for r in doc.get("resources", [])
                         if isinstance(r, dict) and r.get("destination") in targets
                         and isinstance(r.get("id"), str)}
            stages = {"all": {"substantive", "indexes", "footers", "master"},
                      "content": {"substantive"}, "navigation": {"indexes", "footers"},
                      "master": {"master"}}[phase]
            issues = plan.issues + service.validate_registry_structure(plan, full,
                                      selected_resources=resources, selected_stages=stages, document=doc)
            issues += await service.assess_destinations(doc, plan)
            emoji_markup, emoji_issues = await service.resolve_custom_emojis(plan)
            issues += emoji_issues
            if issues:
                raise PublicationError("Preview errors: " + "; ".join(issues[:8]) + " (use /publish_preview)")
            job = service.make_job(doc, plan, channel=channel, phase=phase, mode=mode,
                                   emoji_markup=emoji_markup,
                                   notify_user_id=interaction.user.id,
                                   notify_channel_id=interaction.channel_id)
            service.start_job(job["job_id"])
            await interaction.edit_original_response(content=(
                f"Publication started for `{channel or 'ALL'}` (phase `{phase}`, mode `{mode}`). "
                f"Job ID: `{job['job_id']}`; {plan.message_count} planned messages "
                f"({sum(s.reservation for s in plan.steps)} early reservations; new or unchanged). Use `/publish_status`, `/publish_pause`, "
                "`/publish_resume`, and `/publish_links`. Completion JSON snapshots are saved and sent to the original command channel if it is private; "
                "use `/publish_progress` to retrieve them."
            ))
        except Exception as exc:
            LOGGER.exception("Publication start failed")
            await interaction.edit_original_response(content=f"Publication start failed: {short_error(exc)}")

    @tree.command(name="publish_status", description="Check deployment progress, checkpoint, or error.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def publish_status(interaction: discord.Interaction, job_id: str = ""):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        try:
            job = service.find_job(job_id, interaction.user.id, latest_if_many=True)
            await interaction.response.send_message(
                f"Job `{job['job_id']}`: **{job['status']}**. "
                f"Channel: `{job.get('channel_selector') or 'ALL'}`; phase: `{job.get('publication_phase', 'all')}`; mode: `{job.get('publication_mode', 'manifest')}`. "
                f"Step {job['cursor']}/{job['step_count']}; "
                f"new: {job['success_count']}; edited: {job['edit_count']}; unchanged: {job['unchanged_count']}.\n"
                f"Progress snapshots: {len(job.get('progress_exports', {}))} saved; "
                f"{sum(v.get('delivery') == 'sent' for v in job.get('progress_exports', {}).values())} delivered; "
                f"{sum(v.get('delivery') == 'failed' for v in job.get('progress_exports', {}).values())} delivery failures. "
                "Use `/publish_progress` to retrieve.\n"
                f"Pause: {job.get('pause_reason') or '(none)'}\n"
                f"Required manual links: {job.get('required_bindings', [])}\n"
                f"Error: {str(job.get('error') or '(none)')[:1200]}", ephemeral=True)
        except Exception as exc:
            await interaction.response.send_message(f"Status error: {short_error(exc)}", ephemeral=True)

    @tree.command(name="publish_pause", description="Pause an active publication after the current message.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def publish_pause(interaction: discord.Interaction):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        service.pause_flag = True
        await interaction.response.send_message("Pause requested. The bot will pause after the current operation.", ephemeral=True)

    @tree.command(name="publish_bind", description="Register the message URL produced manually at a YAGPDB checkpoint.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def publish_bind(interaction: discord.Interaction, message_url: str,
                           key: str = "", job_id: str = ""):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        try:
            if service.resetting:
                raise PublicationError("A publication state change is in progress; retry afterward")
            job = service.find_job(job_id, interaction.user.id,
                                   allowed_statuses={"paused"})
            doc = read_json(service.manifest_path(job["job_id"]))
            if job["status"] != "paused":
                raise PublicationError("Bind manual links while the job is paused")
            if not key.strip():
                required = job.get("required_bindings", [])
                if len(required) == 1:
                    key = required[0]
                else:
                    raise PublicationError("Several or no manual binding keys at this checkpoint. "
                                           "Supply a key from /publish_status.")
            if key not in doc.get("manual_links", []):
                raise PublicationError("Key is not declared in this publication's manual_links")
            if key not in job.get("required_bindings", []):
                raise PublicationError("This checkpoint does not require that manual link")
            await service.bind_manual_link(job, key, message_url)
            await interaction.response.send_message(f"Registered manual link `{key}`; use /publish_resume after completing YAGPDB.", ephemeral=True)
        except Exception as exc:
            await interaction.response.send_message(f"Link bind failed: {short_error(exc)}", ephemeral=True)

    @tree.command(name="publish_resume", description="Resume a paused/interrupted publication after the manual step.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def publish_resume(interaction: discord.Interaction, job_id: str = ""):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        try:
            job = service.find_job(job_id, interaction.user.id,
                                   allowed_statuses={"paused", "ready", "error", "running", "blocked"})
            job_id = job["job_id"]
            if job["status"] not in ("paused", "ready", "error", "running", "blocked"):
                raise PublicationError(f"Job is {job['status']}; not resumable by this command")
            if service.task is not None and not service.task.done():
                raise PublicationError("A publication is already running")
            # A pending send after a power loss is reconciled by the runner first.
            # If it cannot be reconciled automatically, /publish_reconcile is required.
            # ROSY-AUTO-BIND: link the YAGPDB message posted at this checkpoint automatically.
            import rosy_publish_safety
            job = await rosy_publish_safety.auto_bind(service, job)
            missing = [key for key in job.get("required_bindings", [])
                       if key not in job.get("manual_links", {}) or
                       job["manual_links"][key] != service.registry["manual_links"].get(key)]
            if missing:
                raise PublicationError("Register required manual YAGPDB links first: " + ", ".join(missing))
            silent = service.forum_yagpdb_pause(job) is not None
            service.start_job(job_id)
        except Exception as exc:
            await interaction.response.send_message(f"Cannot resume: {short_error(exc)}", ephemeral=True)
            return
        if silent:
            await acknowledge_resume_silently(interaction)
        else:
            await interaction.response.send_message(f"Resumed job `{job_id}`.", ephemeral=True)

    @tree.command(name="publish_redo", description="Preview or rebuild the last forum destination, then continue its publication job.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(file="Corrected full publication JSON", channel="Optional destination key; defaults to the last published destination",
                           confirm="Leave blank for preview; type REDO to create the replacement", job_id="Original paused or completed publication job ID")
    async def publish_redo(interaction: discord.Interaction, file: discord.Attachment,
                           channel: str = "", confirm: str = "", job_id: str = ""):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if confirm.strip() not in ("", "REDO"):
                raise PublicationError("Leave confirm blank for a preview, or type REDO exactly")
            job = service.find_job(job_id, interaction.user.id,
                       allowed_statuses={"paused", "error", "blocked", "completed", "ready", "running"}, latest_if_many=True)
            document = await attachment_json(file)
            new_job, report = await service.prepare_redo(job, document, channel,
                           confirm=confirm.strip() == "REDO", requester_id=interaction.user.id,
                           notify_channel_id=interaction.channel_id)
            if new_job is None:
                await interaction.edit_original_response(content=discord_clip("**Redo preview only.** " + report +
                       " No changes made. Repeat with confirm: REDO to proceed."))
                return
            service.start_job(new_job["job_id"])
            await interaction.edit_original_response(content=discord_clip("**Redo started.** " + report +
                    f" New continuation job: `{new_job['job_id']}`. Use `/publish_resume` with this job ID at checkpoints. "
                    "Keep the old forum post until the replacement has been verified."))
        except Exception as exc:
            LOGGER.exception("Publication redo failed")
            await interaction.edit_original_response(content=f"Redo failed: {short_error(exc)}")

    @tree.command(name="publish_points", description="List saved publication restart points and their recorded progress.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def publish_points(interaction: discord.Interaction, job_id: str = ""):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            job = service.find_job(job_id, interaction.user.id,
                allowed_statuses={"paused", "error", "blocked", "completed", "ready", "running"})
            doc = read_json(service.manifest_path(job["job_id"]))
            if fingerprint(doc) != job.get("manifest_sha256"):
                raise PublicationError("Saved manifest changed")
            points = [(r["id"], r["destination"]) for r in doc["resources"]]
            if doc.get("master_index"):
                points.append(("master_index", doc["master_index"]["destination"]))
            lines = [f"Job {job['job_id']} | {job['status']} | mode {job.get('publication_mode', 'manifest')}",
                     "Use an exact resource ID for /publish_restart. Counts are recorded messages, not a completion guarantee.", ""]
            for n, (rid, dest) in enumerate(points, 1):
                count = sum(v.get("resource") == rid for v in service.registry["messages"].values())
                lines.append(f"{n:02d}. {rid} | {dest} | {count} recorded messages")
            path = ROOT / f"restart-points-{job['job_id']}.txt"
            path.write_text("\n".join(lines)+"\n", encoding="utf-8")
            await send_file_or_path(interaction, f"Restart points for `{job['job_id']}`. Use `point` with a resource ID from the attached list.", path)
        except Exception as exc:
            await interaction.edit_original_response(content=f"Cannot list restart points: {short_error(exc)}")

    @tree.command(name="publish_restart", description="Preview or rebuild publication from a chosen document onward.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(point="Resource ID or unambiguous destination key; /publish_points lists them",
                           position="from: rebuild this document too; after: keep it if complete",
                           mode="inherit original pacing, or choose a new mode",
                           file="Optional updated full JSON; otherwise use the saved manifest",
                           confirm="Leave blank to preview; type RESTART to commit and start",
                           job_id="Full publication job ID; optional when unambiguous",
                           repair_hero="Restore missing retained starter hero embeds in place on confirmation only")
    async def publish_restart(interaction: discord.Interaction, point: str,
                              position: Literal["from", "after"] = "from",
                              mode: Literal["inherit", "manifest", "each_forum", "yagpdb"] = "inherit",
                              file: discord.Attachment | None = None, confirm: str = "", job_id: str = "",
                              repair_hero: bool = False):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if confirm.strip() not in ("", "RESTART"):
                raise PublicationError("Leave confirm blank for preview, or type RESTART exactly")
            job = service.find_job(job_id, interaction.user.id,
                       allowed_statuses={"paused", "error", "blocked", "completed", "ready", "running"})
            doc = await attachment_json(file) if file is not None else read_json(service.manifest_path(job["job_id"]))
            new_job, report = await service.prepare_restart(job, doc, point, position, mode,
                confirm=confirm.strip() == "RESTART", requester_id=interaction.user.id,
                notify_channel_id=interaction.channel_id, repair_hero=repair_hero)
            if new_job is None:
                path = ROOT / f"restart-preview-{uuid4().hex[:12]}.txt"
                path.write_text(report+"\n", encoding="utf-8")
                await send_file_or_path(interaction,
                    "**Restart preview only.** No publication state changed. Read the attached report, including any fixed-channel cleanup requirements. Repeat with `confirm: RESTART` to begin.", path)
                return
            service.start_job(new_job["job_id"])
            await interaction.edit_original_response(content=discord_clip(
                f"**Restart started at `{new_job['restart_point']}`.** New job: `{new_job['job_id']}`; "
                f"mode `{new_job['publication_mode']}`. Earlier messages and anchors are preserved. "
                "Old forum posts remain in Discord. Verify the replacements before archiving/deleting old posts. "
                "Use `/publish_resume` with the new job ID at pauses."
                + ("\nHero image results: " + "; ".join(new_job.get("restart_hero_results", []))
                   if new_job.get("restart_hero_results") else "")))
        except Exception as exc:
            LOGGER.exception("Publication restart failed")
            await interaction.edit_original_response(content=f"Restart failed: {short_error(exc)}")

    @publish_restart.autocomplete("point")
    async def restart_point_autocomplete(interaction: discord.Interaction, current: str):
        if ensure_ownership(interaction, guild_id) is None:
            return []
        try:
            selected = getattr(interaction.namespace, "job_id", "") or ""
            job = service.find_job(selected, interaction.user.id,
                 allowed_statuses={"paused", "error", "blocked", "completed", "ready", "running"})
            doc = read_json(service.manifest_path(job["job_id"]))
            points = [(r["id"], r.get("title", r["id"]), r["destination"]) for r in doc["resources"]]
            if doc.get("master_index"):
                points.append(("master_index", "Master document directory", doc["master_index"]["destination"]))
            q = current.lower()
            return [app_commands.Choice(name=f"{rid} - {title}"[:100], value=rid)
                    for rid, title, dest in points if q in f"{rid} {title} {dest}".lower()][:25]
        except Exception:
            return []

    @tree.command(name="publish_rebuild", description="Rebuild selected documents and their link dependents; never edit messages.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(point="Resource ID, destination key, or Discord channel/forum ID",
                           file="Updated manifest (optional); unselected content stays unchanged",
                           mode="inherit original pacing, or choose a new mode",
                           confirm="Blank for preview; REBUILD to commit and start",
                           job_id="Completed source job ID (choose the latest relevant job)",
                           reserve="Reserve later forum starter links early; no placeholder messages or edits")
    async def publish_rebuild(interaction: discord.Interaction, point: str,
                              file: discord.Attachment | None = None,
                              mode: Literal["inherit", "manifest", "each_forum", "yagpdb"] = "inherit",
                              confirm: str = "", job_id: str = "", reserve: bool | None = None):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if confirm.strip() not in ("", "REBUILD"):
                raise PublicationError("Leave confirm blank for preview, or type REBUILD exactly")
            job = service.find_job(job_id, interaction.user.id, allowed_statuses={"completed"})
            doc = await attachment_json(file) if file is not None else read_json(service.manifest_path(job["job_id"]))
            if reserve is not None:
                doc.setdefault("settings", {})["reserve_forum_posts"] = reserve
            new_job, report = await service.prepare_restart(job, doc, point, "from", mode,
                confirm=confirm.strip() == "REBUILD", requester_id=interaction.user.id,
                notify_channel_id=interaction.channel_id, selective=True)
            if new_job is None:
                path = ROOT / f"rebuild-preview-{uuid4().hex[:12]}.txt"
                path.write_text(report+"\n", encoding="utf-8")
                await send_file_or_path(interaction, "**Selective rebuild preview.** No messages or registry records changed. Review the report, then repeat with `confirm: REBUILD`.", path)
                return
            service.start_job(new_job["job_id"])
            await interaction.edit_original_response(content=discord_clip(
                f"**Selective rebuild started.** Job `{new_job['job_id']}`. Rebuilding: " +
                ", ".join(new_job["rebuild_resources"]) +
                ". Unaffected records remain intact. Verify replacements before archiving/deleting old forum posts. Use /publish_resume at pauses."))
        except Exception as exc:
            LOGGER.exception("Selective rebuild failed")
            await interaction.edit_original_response(content=f"Rebuild failed: {short_error(exc)}")

    @publish_rebuild.autocomplete("point")
    async def rebuild_point_autocomplete(interaction: discord.Interaction, current: str):
        if ensure_ownership(interaction, guild_id) is None:
            return []
        try:
            selected = getattr(interaction.namespace, "job_id", "") or ""
            job = service.find_job(selected, interaction.user.id, allowed_statuses={"completed"}, latest_if_many=True)
            doc = read_json(service.manifest_path(job["job_id"]))
            q = current.lower()
            choices = [(d, f"{d} - entire destination") for d in doc["destinations"]]
            choices += [(r["id"], f"{r['id']} - {r.get('title',r['id'])}") for r in doc["resources"]]
            if doc.get("master_index"): choices.append(("master_index", "Master directory"))
            return [app_commands.Choice(name=label[:100], value=key) for key,label in choices if q in label.lower()][:25]
        except Exception:
            return []

    @tree.command(name="publish_repair_footers", description="Finish missing footers in place and continue the saved job.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(confirm="Blank for preview; type REPAIR to continue", job_id="Saved paused publication job ID")
    async def publish_repair_footers(interaction: discord.Interaction, confirm: str = "", job_id: str = ""):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if confirm.strip() not in ("", "REPAIR"):
                raise PublicationError("Leave confirm blank for a preview or type REPAIR exactly")
            job = service.find_job(job_id, interaction.user.id,
                        allowed_statuses={"paused", "error", "blocked", "completed", "ready", "running"}, latest_if_many=True)
            new_job, report = await service.prepare_footer_repair(job, confirm=confirm.strip() == "REPAIR",
                requester_id=interaction.user.id, notify_channel_id=interaction.channel_id)
            if new_job is None:
                await interaction.edit_original_response(content=discord_clip("**Footer repair preview only.** " + report +
                    " No changes made. Repeat with confirm: REPAIR to proceed."))
                return
            service.start_job(new_job["job_id"])
            await interaction.edit_original_response(content=discord_clip("**Footer repair started.** " + report +
                f" New continuation job: `{new_job['job_id']}`. Use `/publish_resume` with this job ID."))
        except Exception as exc:
            LOGGER.exception("Footer repair failed")
            await interaction.edit_original_response(content=f"Footer repair failed: {short_error(exc)}")

    @tree.command(name="publish_reconcile", description="Recover an uncertain sent message by providing its actual Discord link.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def publish_reconcile(interaction: discord.Interaction, job_id: str, message_url: str):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if service.resetting:
                raise PublicationError("A publication state change is in progress; retry afterward")
            if service.task is not None and not service.task.done():
                raise PublicationError("Pause the publisher before reconciliation")
            job = service.load_job(job_id)
            pending = job.get("pending")
            if not isinstance(pending, dict):
                raise PublicationError("Job has no unresolved pending send")
            doc, plan = service.validate_job_document(job)
            step = next((s for s in plan.steps if s.key == pending.get("key")), None)
            if step is None:
                raise PublicationError("Pending key is not present in the saved publication manifest")
            channel_id, message_id = parse_message_url(message_url, guild_id)
            channel = await service.fetch_channel(channel_id)
            message = await channel.fetch_message(message_id)
            if message.author.id != service.client.user.id or message.content != pending["content"]:
                raise PublicationError("That message was not sent by this bot with the exact pending content")
            if pending.get("operation") == "send" and channel_id != int(pending["channel_id"]):
                raise PublicationError("Message belongs to a different destination channel")
            if pending.get("operation") == "forum_create":
                if not isinstance(channel, discord.Thread) or channel.parent_id != int(pending["forum_id"]):
                    raise PublicationError("Message is not in a thread under the intended forum")
                if message_id != channel_id:
                    raise PublicationError("Forum reconciliation requires the original starter message, not a reply")
                if pending.get("embed_url") and pending["embed_url"] not in [getattr(getattr(e, "image", None), "url", None) for e in message.embeds]:
                    raise PublicationError("Starter image does not match the pending reservation")
                service.registry["destinations"][pending.get("registry_key", pending["destination"])] = {
                    "thread_id": str(channel.id), "forum_id": pending["forum_id"], "name": channel.name,
                }
                service.persist_registry()
            service._record_message(step, message, pending["content"])
            job["pending"] = None
            job["cursor"] += 1
            job["status"] = "paused"
            job["pause_reason"] = "Uncertain send was reconciled; use /publish_resume"
            job["error"] = None
            service.save_job(job)
            await interaction.edit_original_response(content=f"Recovered `{step.key}` as {message.jump_url}. Resume with `/publish_resume`.")
        except Exception as exc:
            await interaction.edit_original_response(content=f"Reconciliation failed: {type(exc).__name__}: {exc}")

    @tree.command(name="publish_progress", description="Privately download a saved publication-completion JSON snapshot.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(job_id="Saved job ID; blank selects your latest job",
                           resource="Exact resource ID from /publish_points; blank selects the latest snapshot")
    async def publish_progress(interaction: discord.Interaction, job_id: str = "", resource: str = ""):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            job = service.find_job(job_id, interaction.user.id, latest_if_many=True)
            path = service.find_progress_snapshot(job, resource.strip().lower())
            await send_file_or_path(interaction,
                f"Private cumulative progress snapshot for job `{job['job_id']}`. Contains staff documentation.", path)
        except Exception as exc:
            await interaction.edit_original_response(content=f"Progress export failed: {short_error(exc)}")

    @tree.command(name="publish_links", description="Export saved message IDs, section permalinks, and created forum threads.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def publish_links(interaction: discord.Interaction):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            path = ROOT / f"publication-links-{uuid4().hex[:12]}.json"
            write_json(path, service.links_export())
            await send_file_or_path(interaction, "Current publication registry (IDs and permanent message URLs).", path)
        except Exception as exc:
            await interaction.edit_original_response(content=f"Link export failed: {exc}")

    @tree.command(name="export_server_structure", description="Privately export all server channels, categories, roles and permissions to JSON.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def export_server_structure(interaction: discord.Interaction):
        guild = ensure_ownership(interaction, guild_id)
        if guild is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            data = await collect_server_structure(client, guild, interaction.user.id)
            folder = ROOT / "server_exports"
            folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            path = folder / f"rosehaven-server-structure-{guild.id}-{stamp}-{uuid4().hex[:6]}.json"
            write_json(path, data)
            counts = data['counts']
            summary = (f"Private server structure export: {counts['channels']} channels, "
                       f"{counts['categories']} categories, {counts['roles']} roles, "
                       f"{counts['permission_overwrites']} permission overwrites. "
                       "No messages, threads or forum posts included. "
                       "Do not post this configuration publicly.")
            if not data['complete']:
                summary += f" **Export may be incomplete:** {len(data['warnings'])} warning(s); inspect the JSON."
            attachment = None
            try:
                attachment = discord.File(path, filename=path.name)
                await interaction.edit_original_response(content=summary, attachments=[attachment],
                                                         allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                await interaction.edit_original_response(content=discord_clip(f"{summary}\nDiscord could not attach the file. Saved locally at `{path}`."),
                                                         allowed_mentions=discord.AllowedMentions.none())
            finally:
                if attachment is not None:
                    attachment.close()
        except Exception as exc:
            LOGGER.exception("Private server structure export failed")
            await interaction.edit_original_response(content=f"Server structure export failed: {short_error(exc)}",
                                                     allowed_mentions=discord.AllowedMentions.none())

    @tree.command(name="publish_reset", description="Back up and clear publication progress (does not delete Discord posts).", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(confirm="Type RESET to clear publication jobs and saved links after making a backup")
    async def publish_reset(interaction: discord.Interaction, confirm: str):
        if ensure_ownership(interaction, guild_id) is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        if confirm.strip() != "RESET":
            await interaction.response.send_message(
                "No changes made. To reset publication records, run `/publish_reset` "
                "with the `confirm` field set to `RESET`. Existing Discord posts will NOT be deleted.",
                ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await service.reset_publication_state()
            await interaction.edit_original_response(content=discord_clip(
                "**Publication state reset.** Saved jobs and published-link records were cleared. "
                f"Previous records: {result['jobs']} job(s), {result['messages']} message(s), "
                f"{result['anchors']} anchor(s).\n"
                f"Backup folder: `{result['backup']}`\n"
                "The publication JSON, channel-operation history, and existing Discord "
                "posts were not changed. Remove old test forum posts manually before publishing again."))
        except Exception as exc:
            LOGGER.exception("Publication-state reset failed")
            await interaction.edit_original_response(content=f"State reset failed: {short_error(exc)}")

    @tree.command(name="channels_preview", description="Preview JSON channel/category creations and permanent deletions.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(operation_id="Optional JSON operation id to preview just one channel creation/deletion")
    async def channels_preview(interaction: discord.Interaction, file: discord.Attachment,
                               operation_id: str = ""):
        guild = ensure_ownership(interaction, guild_id)
        if guild is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            ops = parse_channel_ops(await attachment_json(file), guild_id)
            chosen = [op for _, op in choose_channel_ops(ops, operation_id)]
            path = ROOT / f"channels-preview-{uuid4().hex[:12]}.txt"
            path.write_text(await channel_ops_preview(guild, chosen), encoding="utf-8")
            await send_file_or_path(interaction, "Preview complete. No channel was created or deleted.", path)
        except Exception as exc:
            await interaction.edit_original_response(content=f"Channel preview error: {exc}")

    @tree.command(name="channels_apply", description="Apply JSON channel operations in small batches; deletions require confirmation.", guild=scope)
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(confirm_deletions="Must be true to allow any delete operation; deletions are permanent",
                           operation_id="Optional JSON operation id; run just this channel creation/deletion")
    async def channels_apply(interaction: discord.Interaction, file: discord.Attachment,
                             confirm_deletions: bool = False, max_ops: app_commands.Range[int, 1, 20] = 10,
                             operation_id: str = ""):
        guild = ensure_ownership(interaction, guild_id)
        if guild is None:
            await interaction.response.send_message("Configured server administrator only", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if service.resetting:
                raise PublicationError("A publication state change is in progress; retry afterward")
            if service.task is not None and not service.task.done():
                raise PublicationError("Do not change channel structure during active publication")
            if service.channels_lock.locked():
                raise PublicationError("A channel-operation batch is already running")
            async with service.channels_lock:
                await _channel_apply_locked(interaction, guild, file, confirm_deletions, max_ops, operation_id)
        except Exception as exc:
            LOGGER.exception("Channel operations failed")
            await interaction.edit_original_response(content=f"Channel operation error: {type(exc).__name__}: {exc}")

    async def _channel_apply_locked(interaction: discord.Interaction, guild: discord.Guild,
                                    file: discord.Attachment, confirm_deletions: bool,
                                    max_ops: int, operation_id: str):
            ops = parse_channel_ops(await attachment_json(file), guild_id)
            selected = choose_channel_ops(ops, operation_id)
            # Repeat-run prevention: channel creation is not idempotent unless the JSON has a
            # stable operation ID; require each create to carry an explicit ID and checkpoint it.
            executed_path = ROOT / "executed-channel-operations.json"
            performed = read_json(executed_path) if executed_path.exists() else {}
            manifest_id = fingerprint({"guild_id": str(guild_id), "channel_operations": ops})
            todo = []
            for n, op in selected:
                unique_key = manifest_id + ":" + str(n)
                previous = performed.get(unique_key)
                if previous and previous.get("status") == "done":
                    continue
                if previous and previous.get("status") == "pending":
                    raise PublicationError(f"Channel operation {n+1} may have executed before a crash. "
                                           "Inspect your server and resolve the pending record manually; refusing duplicate creation/deletion.")
                todo.append((n, op, unique_key))
            # Persist an in-flight marker BEFORE calling Discord to avoid blind re-creation.
            logs = []
            published_ids = {int(msg["channel_id"]) for msg in service.registry["messages"].values()}
            for original_index, op, unique_key in todo[:max_ops]:
                if op["action"] == "delete" and not confirm_deletions:
                    logs.append(f"#{original_index+1} SKIPPED: confirm_deletions=false")
                    continue
                performed[unique_key] = {"status": "pending", "started_utc": timestamp(), "description": op}
                write_json(executed_path, performed)
                lines = await channel_ops_apply(client, guild, [op], confirm_deletions=confirm_deletions,
                                                max_ops=1, published_channel_ids=published_ids)
                logs += [f"#{original_index+1} {line}" for line in lines]
                if any(line.startswith("OK ") for line in lines):
                    performed[unique_key] = {"status": "done", "completed_utc": timestamp(), "description": op}
                    write_json(executed_path, performed)
                else:
                    # On a rejected operation, preserve pending state if Discord could have acted.
                    # An admin must inspect the server before retrying to avoid duplicates.
                    break
            path = ROOT / f"channels-result-{uuid4().hex[:12]}.txt"
            path.write_text("\n".join(logs or ["No pending operations for this selection."]) + "\n", encoding="utf-8")
            await send_file_or_path(interaction, f"Channel operations processed: {len(logs)}; "
                                    f"deferred: {max(0, len(todo)-max_ops)}. See report for created IDs.", path)

    # ROSY-PUBLISH-SAFETY: posted-links ledger, reset archiving and /publish_export.
    import rosy_publish_safety
    rosy_publish_safety.install(client, guild_id, service)
    # Rosy server manager extension hook
    from rosy_server_manager import register_server_manager
    register_server_manager(client, guild_id, service)
    return service
