from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any


class XServiceError(RuntimeError):
    pass


@dataclass(frozen=True)
class XPostResult:
    post_id: str
    text: str


class XClientService:
    """Small async wrapper around X's official synchronous Python XDK."""

    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        access_token: str,
        access_token_secret: str,
        username: str = "",
    ) -> None:
        self.username = username.lstrip("@")
        self._client: Any = None
        self._authenticated_user_id: str | None = None
        self._credentials = {
            "api_key": api_key,
            "api_secret": api_secret,
            "access_token": access_token,
            "access_token_secret": access_token_secret,
        }

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            from xdk import Client
            from xdk.oauth1_auth import OAuth1
        except ImportError as exc:
            raise XServiceError(
                "The X Python XDK is not installed. Install requirements.txt first."
            ) from exc

        self._client = Client(auth=OAuth1(callback="oob", **self._credentials))
        return self._client

    async def create_post(
        self,
        text: str,
        *,
        reply_to: str | None = None,
        community_id: str | None = None,
    ) -> XPostResult:
        return await asyncio.to_thread(
            self._create_post_sync, text, reply_to, community_id
        )

    def _create_post_sync(
        self,
        text: str,
        reply_to: str | None,
        community_id: str | None,
    ) -> XPostResult:
        try:
            from xdk.posts.models import CreateRequest, CreateRequestReply
        except ImportError as exc:
            raise XServiceError(
                "The X Python XDK is not installed. Install requirements.txt first."
            ) from exc

        kwargs: dict[str, Any] = {"text": text}
        if reply_to:
            kwargs["reply"] = CreateRequestReply(in_reply_to_tweet_id=reply_to)
        if community_id:
            kwargs["community_id"] = community_id

        try:
            response = self._get_client().posts.create(body=CreateRequest(**kwargs))
        except Exception as exc:
            raise XServiceError(f"X create post failed: {exc}") from exc

        data = getattr(response, "data", None)
        post_id = _field(data, "id")
        returned_text = _field(data, "text")
        if not post_id:
            raise XServiceError("X returned no post ID")
        return XPostResult(post_id=str(post_id), text=str(returned_text or text))

    async def find_recent_exact_post(
        self,
        text: str,
        *,
        start_time: str | None = None,
        max_results: int = 10,
    ) -> XPostResult | None:
        """Recover a possibly-created X post after an ambiguous process crash."""
        return await asyncio.to_thread(
            self._find_recent_exact_post_sync,
            text,
            start_time,
            max_results,
        )

    def _find_recent_exact_post_sync(
        self,
        text: str,
        start_time: str | None,
        max_results: int,
    ) -> XPostResult | None:
        client = self._get_client()
        try:
            user_id = self._get_authenticated_user_id_sync()
            kwargs: dict[str, Any] = {
                "id": user_id,
                "max_results": max(5, min(max_results, 100)),
                "tweet_fields": ["created_at"],
            }
            if start_time:
                kwargs["start_time"] = start_time

            pages = client.users.get_posts(**kwargs)
            for page in pages:
                for post in getattr(page, "data", None) or []:
                    post_text = _field(post, "text")
                    post_id = _field(post, "id")
                    if post_text == text and post_id:
                        return XPostResult(post_id=str(post_id), text=str(post_text))
                break
        except Exception as exc:
            raise XServiceError(f"X recovery lookup failed: {exc}") from exc
        return None

    def _get_authenticated_user_id_sync(self) -> str:
        if self._authenticated_user_id:
            return self._authenticated_user_id
        try:
            response = self._get_client().users.get_me()
        except Exception as exc:
            raise XServiceError(f"X authenticated-user lookup failed: {exc}") from exc
        data = getattr(response, "data", None)
        user_id = _field(data, "id")
        if not user_id:
            raise XServiceError("X returned no authenticated user ID")
        self._authenticated_user_id = str(user_id)
        return self._authenticated_user_id

    def post_url(self, post_id: str) -> str:
        if self.username:
            return f"https://x.com/{self.username}/status/{post_id}"
        return f"https://x.com/i/web/status/{post_id}"


def _field(value: Any, name: str) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)
