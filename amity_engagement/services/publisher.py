from __future__ import annotations

import hashlib
import logging
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone

from amity_engagement.content_store import ArtMonth, ContentStore
from amity_engagement.formatting.discord_formatter import art_text, qotd_text
from amity_engagement.formatting.x_formatter import art_thread, qotd_thread
from amity_engagement.services.discord_client import DiscordWebhookService
from amity_engagement.services.x_client import XClientService
from amity_engagement.utils.state_manager import StateManager


log = logging.getLogger(__name__)


class Publisher:
    def __init__(
        self,
        *,
        content: ContentStore,
        state: StateManager,
        x_service: XClientService | None,
        qotd_discord_service: DiscordWebhookService | None,
        art_discord_service: DiscordWebhookService | None,
        dry_run: bool,
        qotd_mode: str = "auto",
        qotd_role_id: int | None = None,
        qotd_opt_out_url: str | None = None,
        qotd_community_id: str | None = None,
    ) -> None:
        self.content = content
        self.state = state
        self.x = x_service
        self.qotd_discord = qotd_discord_service
        self.art_discord = art_discord_service
        self.dry_run = dry_run
        self.qotd_mode = qotd_mode
        self.qotd_role_id = qotd_role_id
        self.qotd_opt_out_url = qotd_opt_out_url
        self.qotd_community_id = qotd_community_id

    async def publish_qotd(self, target: date, *, force: bool = False) -> dict:
        prompt = self.content.qotd_for_date(target, category=self.qotd_mode)
        job_id = f"qotd:{target.isoformat()}"
        content_hash = _hash(prompt.text)
        existing = self.state.get(job_id)
        if existing and existing.get("status") == "complete" and not force:
            return {"job_id": job_id, "status": "already_complete"}

        posts = qotd_thread(prompt.text, prompt.category)
        if self.dry_run:
            return {
                "job_id": job_id,
                "status": "dry_run",
                "category": prompt.category,
                "x_posts": posts,
                "discord": qotd_text(
                    None,
                    role_id=self.qotd_role_id,
                    opt_out_url=self.qotd_opt_out_url,
                ),
            }

        if self.qotd_discord is None:
            raise RuntimeError("QOTD Discord webhook is not configured")

        self.state.ensure_job(job_id, prompt_id=prompt.prompt_id, content_hash=content_hash)
        self._assert_job_content(job_id, prompt.prompt_id, content_hash)

        try:
            x_ids = await self._ensure_x_thread(
                job_id, posts, root_community_id=self.qotd_community_id
            )

            job = self.state.get(job_id) or {}
            discord_ids = list(job.get("discord_message_ids") or [])
            if not discord_ids:
                if self.qotd_discord is None or self.x is None:
                    raise RuntimeError("QOTD Discord webhook or X service is not configured")
                url = self.x.post_url(x_ids[0])
                discord_ids = await self.qotd_discord.send(
                    qotd_text(
                        url,
                        role_id=self.qotd_role_id,
                        opt_out_url=self.qotd_opt_out_url,
                    ),
                    allowed_role_id=self.qotd_role_id,
                )
                self.state.update(
                    job_id,
                    status="discord_posted",
                    discord_message_ids=discord_ids,
                    last_error=None,
                )
                log.info("discord qotd posted job=%s ids=%s", job_id, discord_ids)

            final = self.state.update(job_id, status="complete", last_error=None)
            return {"job_id": job_id, "category": prompt.category, **final}
        except Exception as exc:
            self.state.update(job_id, last_error=str(exc))
            log.exception("qotd job failed job=%s", job_id)
            raise

    async def publish_art(self, target: date, *, force: bool = False) -> dict:
        art = self.content.art_for_month(target.month)
        job_id = f"art:{target.strftime('%Y-%m')}"
        content_hash = _hash(_art_hash_text(art))
        existing = self.state.get(job_id)
        if existing and existing.get("status") == "complete" and not force:
            return {"job_id": job_id, "status": "already_complete"}

        trend_dicts = [asdict(trend) for trend in art.trends]
        posts = art_thread(
            art.month,
            art.monthly_prompt_title,
            art.monthly_prompt,
            trend_dicts,
        )

        if self.dry_run:
            return {
                "job_id": job_id,
                "status": "dry_run",
                "x_posts": posts,
                "discord": art_text(art, None),
            }

        if self.art_discord is None:
            raise RuntimeError("Art Discord webhook is not configured")

        self.state.ensure_job(job_id, prompt_id=art.prompt_id, content_hash=content_hash)
        self._assert_job_content(job_id, art.prompt_id, content_hash)

        try:
            x_ids = await self._ensure_x_thread(job_id, posts)

            job = self.state.get(job_id) or {}
            discord_ids = list(job.get("discord_message_ids") or [])
            if not discord_ids:
                if self.art_discord is None or self.x is None:
                    raise RuntimeError("Art Discord webhook or X service is not configured")
                url = self.x.post_url(x_ids[0])
                discord_ids = await self.art_discord.send(art_text(art, url))
                self.state.update(
                    job_id,
                    status="discord_posted",
                    discord_message_ids=discord_ids,
                    last_error=None,
                )
                log.info("discord art posted job=%s ids=%s", job_id, discord_ids)

            final = self.state.update(job_id, status="complete", last_error=None)
            return {"job_id": job_id, **final}
        except Exception as exc:
            self.state.update(job_id, last_error=str(exc))
            log.exception("art job failed job=%s", job_id)
            raise

    def _assert_job_content(self, job_id: str, prompt_id: str, content_hash: str) -> None:
        job = self.state.get(job_id) or {}
        if job.get("prompt_id") != prompt_id or job.get("content_hash") != content_hash:
            raise RuntimeError(
                f"Stored state for {job_id} belongs to different content. "
                "Do not change QOTD_MODE/content during a partially completed job; "
                "finish or deliberately reset that job first."
            )

    async def _ensure_x_thread(
        self,
        job_id: str,
        posts: list[str],
        *,
        root_community_id: str | None = None,
    ) -> list[str]:
        if self.x is None:
            raise RuntimeError("X service is not configured")
        if not posts:
            raise RuntimeError("Cannot publish an empty X thread")

        job = self.state.get(job_id) or {}
        x_ids = list(job.get("x_post_ids") or [])
        if len(x_ids) > len(posts):
            raise RuntimeError(f"Stored X thread for {job_id} is longer than planned content")

        for index in range(len(x_ids), len(posts)):
            job = self.state.get(job_id) or {}
            pending_index = job.get("x_pending_index")

            if pending_index is not None:
                if pending_index != index:
                    raise RuntimeError(
                        f"Ambiguous X recovery state for {job_id}: pending index "
                        f"{pending_index}, expected {index}"
                    )
                attempted_at = job.get("x_attempted_at")
                start_time = _recovery_start_time(attempted_at)
                recovered = await self.x.find_recent_exact_post(
                    posts[index],
                    start_time=start_time,
                )
                if recovered is not None:
                    x_ids.append(recovered.post_id)
                    self.state.update(
                        job_id,
                        x_post_ids=x_ids,
                        x_pending_index=None,
                        x_pending_text_hash=None,
                        x_attempted_at=None,
                        last_error=None,
                    )
                    log.warning(
                        "recovered ambiguous X post job=%s index=%s id=%s",
                        job_id,
                        index,
                        recovered.post_id,
                    )
                    continue

            attempted_at = datetime.now(timezone.utc).isoformat()
            self.state.update(
                job_id,
                x_pending_index=index,
                x_pending_text_hash=_hash(posts[index]),
                x_attempted_at=attempted_at,
                last_error=None,
            )
            reply_to = x_ids[-1] if x_ids else None
            community_id = root_community_id if index == 0 and reply_to is None else None
            result = await self.x.create_post(
                posts[index],
                reply_to=reply_to,
                community_id=community_id,
            )
            x_ids.append(result.post_id)
            self.state.update(
                job_id,
                x_post_ids=x_ids,
                x_pending_index=None,
                x_pending_text_hash=None,
                x_attempted_at=None,
                last_error=None,
            )
            log.info(
                "x post persisted job=%s index=%s id=%s",
                job_id,
                index,
                result.post_id,
            )

        self.state.update(job_id, status="x_posted", x_post_ids=x_ids, last_error=None)
        return x_ids


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _art_hash_text(art: ArtMonth) -> str:
    lines = [art.monthly_prompt_title, art.monthly_prompt]
    for trend in art.trends:
        lines.extend([trend.name, trend.description, trend.prompt])
    return "\n".join(lines)


def _recovery_start_time(attempted_at: str | None) -> str | None:
    if not attempted_at:
        return None
    try:
        attempted = datetime.fromisoformat(attempted_at)
        if attempted.tzinfo is None:
            attempted = attempted.replace(tzinfo=timezone.utc)
        start = attempted.astimezone(timezone.utc) - timedelta(minutes=5)
        return start.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
