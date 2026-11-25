"""Mount Amity's QOTD/art pipeline onto the existing Rosehaven discord.Client.

Only one Discord client and login are created by main.py. The Amity posting
pipeline continues to send to its configured webhooks and X Community.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from typing import Any

import discord

from amity_engagement.config import Settings
from amity_engagement.content_store import ContentStore
from amity_engagement.formatting.discord_formatter import art_text, qotd_text
from amity_engagement.formatting.x_formatter import qotd_thread
from amity_engagement.scheduler import Scheduler
from amity_engagement.services.discord_client import DiscordWebhookService
from amity_engagement.services.publisher import Publisher
from amity_engagement.services.x_client import XClientService
from amity_engagement.utils.state_manager import StateManager

log = logging.getLogger("amity-engagement")


def _enabled(name: str) -> bool:
    return os.getenv(name, "false").strip().lower() in {"1", "true", "on", "yes"}


class _LockedPublisher:
    """Serialize each job type across scheduler and slash commands.

    The underlying publisher persists X/Discord completion and implements
    idempotent retries; locks close the concurrent manual/scheduler race in a
    single running bot process. Never run the old standalone bot concurrently.
    """

    def __init__(self, publisher: Publisher):
        self._publisher = publisher
        self.qotd_lock = asyncio.Lock()
        self.art_lock = asyncio.Lock()

    async def publish_qotd(self, target):
        async with self.qotd_lock:
            return await self._publisher.publish_qotd(target)

    async def publish_art(self, target):
        async with self.art_lock:
            return await self._publisher.publish_art(target)


class AmityService:
    def __init__(self, settings: Settings, command_guild_id: int):
        self.settings = settings
        self.command_guild_id = command_guild_id
        self.content: ContentStore | None = None
        self.state: StateManager | None = None
        self.publisher: _LockedPublisher | None = None
        self.scheduler: Scheduler | None = None
        self.qotd_webhook: DiscordWebhookService | None = None
        self.art_webhook: DiscordWebhookService | None = None
        self.initialized = False

    async def setup(self) -> None:
        if self.initialized:
            return
        s = self.settings
        self.content = ContentStore(
            s.world_qotd_path,
            s.art_path,
            character_qotd_path=s.character_qotd_path,
            strict=True,
        )
        self.state = StateManager(s.state_path)
        x_service = XClientService(
            api_key=s.x_api_key,
            api_secret=s.x_api_secret,
            access_token=s.x_access_token,
            access_token_secret=s.x_access_token_secret,
            username=s.x_username,
        )
        self.qotd_webhook = (DiscordWebhookService(s.discord_qotd_webhook_url)
                             if s.discord_qotd_webhook_url else None)
        self.art_webhook = (DiscordWebhookService(s.discord_art_webhook_url)
                            if s.discord_art_webhook_url else None)
        original_publisher = Publisher(
            content=self.content,
            state=self.state,
            x_service=x_service,
            qotd_discord_service=self.qotd_webhook,
            art_discord_service=self.art_webhook,
            dry_run=s.dry_run,
            qotd_mode=s.qotd_mode,
            qotd_role_id=s.discord_qotd_role_id,
            qotd_opt_out_url=s.discord_qotd_opt_out_url,
            qotd_community_id=s.x_qotd_community_id,
        )
        self.publisher = _LockedPublisher(original_publisher)
        self.scheduler = Scheduler(
            publisher=self.publisher,
            timezone=s.timezone,
            qotd_time=s.qotd_post_time,
            art_time=s.art_post_time,
            art_enabled=True,
            interval_seconds=s.scheduler_interval_seconds,
        )
        self.initialized = True
        log.info("Amity QOTD and art initialized; commands guild %s; dry_run=%s", self.command_guild_id, s.dry_run)

    async def on_ready(self) -> None:
        if self.scheduler is not None:
            # Idempotent on reconnect: scheduler.start() does not start a second task.
            self.scheduler.start()
            log.info("Amity QOTD and art scheduler active")

    async def close(self) -> None:
        if self.scheduler is not None:
            await self.scheduler.stop()
        for webhook in (self.qotd_webhook, self.art_webhook):
            if webhook is not None:
                await webhook.close()

    async def allowed(self, interaction: discord.Interaction) -> bool:
        if (interaction.guild_id == self.command_guild_id
                and interaction.user is not None
                and interaction.user.id in self.settings.discord_allowed_user_ids):
            return True
        log.warning("Denied Amity command user=%s guild=%s command=%s",
                    getattr(interaction.user, "id", None), interaction.guild_id,
                    getattr(interaction.command, "qualified_name", "unknown"))
        if not interaction.response.is_done():
            await interaction.response.send_message("Not authorized to use Amity commands.", ephemeral=True)
        return False


def register_amity(client: discord.Client, default_guild_id: int) -> AmityService | None:
    """Register six admin slash commands on the Rosehaven CommandTree.

    Off by default until live credentials are deliberately merged into .env.
    QOTD/art destination webhooks may target another server, independently of
    which guild gets the administrative slash commands.
    """
    if not _enabled("AMITY_ENABLED"):
        log.info("Amity QOTD and art integration disabled (AMITY_ENABLED=false)")
        return None

    settings = Settings.from_env()
    guild_text = os.getenv("AMITY_COMMAND_GUILD_ID", "").strip()
    guild_id = int(guild_text) if guild_text else default_guild_id
    if guild_id <= 0:
        raise ValueError("AMITY_COMMAND_GUILD_ID must be a positive Discord guild ID")
    service = AmityService(settings, guild_id)
    guild = discord.Object(id=guild_id)
    tree = client.tree

    @tree.command(name="status", description="Show QOTD and art posting status", guild=guild)
    async def status(interaction: discord.Interaction) -> None:
        if not await service.allowed(interaction):
            return
        if not service.state or not service.content:
            await interaction.response.send_message("Amity is not initialized.", ephemeral=True)
            return
        now = datetime.now(settings.timezone)
        q = service.state.get(f"qotd:{now.date().isoformat()}") or {}
        a = service.state.get(f"art:{now.strftime('%Y-%m')}") or {}
        category = service.content.qotd_category_for_date(now.date(), category=settings.qotd_mode)
        msg = (
            f"Date: {now.date().isoformat()}\n"
            f"QOTD: {q.get('status', 'not started')}\n"
            f"QOTD category: {category}\n"
            f"Art month: {a.get('status', 'not started')}\n"
            f"QOTD X Community: {settings.x_qotd_community_id}\n"
            f"Dry run: {settings.dry_run}"
        )
        await interaction.response.send_message(msg, ephemeral=True)

    @tree.command(name="preview-qotd", description="Preview today's approved QOTD", guild=guild)
    async def preview_qotd(interaction: discord.Interaction) -> None:
        if not await service.allowed(interaction):
            return
        if service.content is None:
            await interaction.response.send_message("Amity is not initialized.", ephemeral=True)
            return
        now = datetime.now(settings.timezone)
        prompt = service.content.qotd_for_date(now.date(), category=settings.qotd_mode)
        posts = qotd_thread(prompt.text, prompt.category)
        preview = qotd_text(
            "https://x.com/i/web/status/<post_id>",
            role_id=settings.discord_qotd_role_id,
            opt_out_url=settings.discord_qotd_opt_out_url,
        )
        msg = f"X post preview:\n{posts[0]}\n\nDiscord webhook preview:\n{preview}"
        await interaction.response.send_message(msg[:1950], ephemeral=True)

    @tree.command(name="preview-art", description="Preview this month's approved art package", guild=guild)
    async def preview_art(interaction: discord.Interaction) -> None:
        if not await service.allowed(interaction):
            return
        if service.content is None:
            await interaction.response.send_message("Amity is not initialized.", ephemeral=True)
            return
        art = service.content.art_for_month(datetime.now(settings.timezone).month)
        msg = art_text(art, None)
        if len(msg) > 1900:
            msg = "Art preview exceeds the interaction character limit. Use DRY_RUN for a local publish test."
        await interaction.response.send_message(msg, ephemeral=True)

    async def publish_qotd_now(interaction: discord.Interaction) -> None:
        if not await service.allowed(interaction):
            return
        if service.publisher is None:
            await interaction.response.send_message("Amity is not initialized.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await service.publisher.publish_qotd(datetime.now(settings.timezone).date())
            await interaction.followup.send(f"QOTD result: {result['status']}", ephemeral=True)
        except Exception:
            log.exception("Manual QOTD publish failed")
            await interaction.followup.send("QOTD publishing failed; check bot logs. Saved state was preserved.", ephemeral=True)

    @tree.command(name="post-qotd", description="Post today's QOTD if not already completed", guild=guild)
    async def post_qotd(interaction: discord.Interaction) -> None:
        await publish_qotd_now(interaction)

    @tree.command(name="force-qotd", description="Post today's QOTD now before its scheduled time", guild=guild)
    async def force_qotd(interaction: discord.Interaction) -> None:
        # Same daily idempotent job; this command does not bypass completed state.
        await publish_qotd_now(interaction)

    @tree.command(name="post-art", description="Post this month's art package if not completed", guild=guild)
    async def post_art(interaction: discord.Interaction) -> None:
        if not await service.allowed(interaction):
            return
        if service.publisher is None:
            await interaction.response.send_message("Amity is not initialized.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await service.publisher.publish_art(datetime.now(settings.timezone).date())
            await interaction.followup.send(f"Art result: {result['status']}", ephemeral=True)
        except Exception:
            log.exception("Manual art publish failed")
            await interaction.followup.send("Art publishing failed; check bot logs. Saved state was preserved.", ephemeral=True)

    # discord.Client has no add_listener() method (that belongs to commands.Bot).
    # main.py's existing on_ready handler invokes service.on_ready() directly.
    log.info("Registered Amity commands for guild %s", guild_id)
    return service
