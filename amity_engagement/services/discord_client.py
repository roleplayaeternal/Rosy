from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiohttp

from amity_engagement.formatting.discord_formatter import split_discord_message


class DiscordServiceError(RuntimeError):
    pass


class DiscordWebhookService:
    """Deliver scheduled content through one incoming Discord webhook.

    The webhook token is embedded in the configured URL, so errors must never log
    or include that URL. Callers explicitly control which single role, if any, may
    be mentioned. User and @everyone/@here mentions are always suppressed.
    """

    def __init__(self, webhook_url: str) -> None:
        self.webhook_url = webhook_url.strip()
        if not self.webhook_url.startswith("https://discord.com/api/webhooks/"):
            raise ValueError("Webhook URL must be a Discord incoming webhook URL")
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def send(self, text: str, *, allowed_role_id: int | None = None) -> list[str]:
        message_ids: list[str] = []
        chunks = split_discord_message(text)
        for index, chunk in enumerate(chunks):
            role_id = allowed_role_id if index == 0 else None
            payload = _webhook_payload(chunk, role_id)
            data = await self._execute(payload)
            message_id = data.get("id") if isinstance(data, dict) else None
            if not message_id:
                raise DiscordServiceError("Discord webhook returned no message ID")
            message_ids.append(str(message_id))
        return message_ids

    async def _execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        session = await self._get_session()
        url = _with_wait(self.webhook_url)
        delays = (1.0, 2.0, 5.0)

        for attempt in range(len(delays) + 1):
            try:
                async with session.post(url, json=payload) as response:
                    body = await response.json(content_type=None)
                    if 200 <= response.status < 300:
                        return body if isinstance(body, dict) else {}

                    if response.status == 429 and attempt < len(delays):
                        retry_after = 1.0
                        if isinstance(body, dict):
                            try:
                                retry_after = max(0.1, float(body.get("retry_after", 1.0)))
                            except (TypeError, ValueError):
                                retry_after = 1.0
                        await asyncio.sleep(retry_after)
                        continue

                    if 500 <= response.status < 600 and attempt < len(delays):
                        await asyncio.sleep(delays[attempt])
                        continue

                    message = "unknown error"
                    if isinstance(body, dict):
                        message = str(body.get("message", message))
                    raise DiscordServiceError(
                        f"Discord webhook send failed status={response.status}: {message}"
                    )
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                if attempt < len(delays):
                    await asyncio.sleep(delays[attempt])
                    continue
                raise DiscordServiceError(f"Discord webhook request failed: {type(exc).__name__}") from exc

        raise DiscordServiceError("Discord webhook send failed after retries")

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=30)
            self._session = aiohttp.ClientSession(
                timeout=timeout,
                headers={"User-Agent": "CommunityEngagementBot/1.0"},
            )
        return self._session


def _webhook_payload(content: str, allowed_role_id: int | None) -> dict[str, Any]:
    allowed_mentions: dict[str, Any] = {"parse": []}
    if allowed_role_id:
        allowed_mentions["roles"] = [str(allowed_role_id)]

    return {
        "content": content,
        "allowed_mentions": allowed_mentions,
    }


def _with_wait(url: str) -> str:
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query["wait"] = "true"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
