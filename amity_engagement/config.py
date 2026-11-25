from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

PACKAGE_DIR = Path(__file__).resolve().parent


def _parse_time(value: str, name: str) -> time:
    try:
        hour, minute = (int(part) for part in value.split(":", 1))
        return time(hour=hour, minute=minute)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must use HH:MM 24-hour format") from exc


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_user_ids(value: str, name: str = "DISCORD_ALLOWED_USER_IDS") -> frozenset[int]:
    parts = [part.strip() for part in value.replace(";", ",").split(",") if part.strip()]
    if not parts:
        raise ValueError(f"{name} must contain at least one Discord user ID")
    try:
        ids = frozenset(int(part) for part in parts)
    except ValueError as exc:
        raise ValueError(f"{name} must be a comma-separated list of numeric Discord user IDs") from exc
    if any(user_id <= 0 for user_id in ids):
        raise ValueError(f"{name} must contain positive Discord user IDs")
    return ids


def _parse_snowflake(value: str, name: str, *, allow_blank: bool = False) -> int:
    value = value.strip()
    if not value and allow_blank:
        return 0
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a numeric Discord ID") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be a positive Discord ID")
    return parsed


def _parse_x_id(value: str, name: str, *, allow_blank: bool = False) -> str:
    value = value.strip()
    if not value and allow_blank:
        return ""
    if not value.isdigit() or not (1 <= len(value) <= 19):
        raise ValueError(f"{name} must be a numeric X ID with 1-19 digits")
    return value


def _qotd_mode(value: str) -> str:
    normalized = value.strip().lower()
    allowed = {"auto", "worldbuilding", "character"}
    if normalized not in allowed:
        raise ValueError(f"QOTD_MODE must be one of: {', '.join(sorted(allowed))}")
    return normalized


@dataclass(frozen=True)
class Settings:
    discord_token: str
    discord_application_id: int
    discord_qotd_webhook_url: str
    discord_art_webhook_url: str
    discord_qotd_role_id: int
    discord_qotd_opt_out_url: str
    discord_allowed_user_ids: frozenset[int]

    x_api_key: str
    x_api_secret: str
    x_access_token: str
    x_access_token_secret: str
    x_username: str
    x_qotd_community_id: str

    timezone: ZoneInfo
    qotd_post_time: time
    art_post_time: time
    world_qotd_path: Path
    character_qotd_path: Path
    art_path: Path
    state_path: Path
    qotd_mode: str
    log_level: str
    dry_run: bool
    scheduler_interval_seconds: int

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> "Settings":
        load_dotenv(dotenv_path=env_file)
        dry_run = _as_bool(os.getenv("DRY_RUN"), False)

        def required(name: str, *, allow_missing_in_dry_run: bool = False) -> str:
            value = os.getenv(name, "").strip()
            if not value and not (dry_run and allow_missing_in_dry_run):
                raise ValueError(f"Missing required environment variable: {name}")
            return value

        application_id = _parse_snowflake(
            os.getenv("DISCORD_APPLICATION_ID", ""),
            "DISCORD_APPLICATION_ID",
            allow_blank=True,
        )
        role_id = _parse_snowflake(
            os.getenv("DISCORD_QOTD_ROLE_ID", "725161552382001203"),
            "DISCORD_QOTD_ROLE_ID",
        )

        def file_path(name: str, default_relative: str) -> Path:
            raw = os.getenv(name, "").strip()
            if not raw:
                return PACKAGE_DIR / default_relative
            path = Path(raw)
            if not path.is_absolute() and path.parts and path.parts[0] in {"content", "state"}:
                return PACKAGE_DIR / path
            return path

        return cls(
            discord_token=(os.getenv("DISCORD_BOT_TOKEN", "").strip()
                           or required("DISCORD_TOKEN", allow_missing_in_dry_run=True)),
            discord_application_id=application_id,
            discord_qotd_webhook_url=(
                os.getenv("DISCORD_QOTD_WEBHOOK_URL", "").strip()
                or required("DISCORD_WEBHOOK_URL", allow_missing_in_dry_run=True)
            ),
            discord_art_webhook_url=required(
                "DISCORD_ART_WEBHOOK_URL", allow_missing_in_dry_run=True
            ),
            discord_qotd_role_id=role_id,
            discord_qotd_opt_out_url=required(
                "DISCORD_QOTD_OPT_OUT_URL", allow_missing_in_dry_run=True
            ),
            discord_allowed_user_ids=_parse_user_ids(
                os.getenv(
                    "DISCORD_ALLOWED_USER_IDS",
                    "",
                )
            ),
            x_api_key=required("X_API_KEY", allow_missing_in_dry_run=True),
            x_api_secret=required("X_API_SECRET", allow_missing_in_dry_run=True),
            x_access_token=required("X_ACCESS_TOKEN", allow_missing_in_dry_run=True),
            x_access_token_secret=required(
                "X_ACCESS_TOKEN_SECRET", allow_missing_in_dry_run=True
            ),
            x_username=os.getenv("X_USERNAME", "").strip(),
            x_qotd_community_id=_parse_x_id(
                required("X_QOTD_COMMUNITY_ID", allow_missing_in_dry_run=True),
                "X_QOTD_COMMUNITY_ID",
                allow_blank=dry_run,
            ),
            timezone=ZoneInfo(os.getenv("TZ", "America/Chicago")),
            qotd_post_time=_parse_time(os.getenv("QOTD_POST_TIME", "12:00"), "QOTD_POST_TIME"),
            art_post_time=_parse_time(os.getenv("ART_POST_TIME", "10:00"), "ART_POST_TIME"),
            world_qotd_path=file_path("WORLD_QOTD_PATH", "content/qotd_worldbuilding.json"),
            character_qotd_path=file_path("CHARACTER_QOTD_PATH", "content/qotd_characters.json"),
            art_path=file_path("ART_PATH", "content/art_prompts.json"),
            state_path=file_path("STATE_PATH", "state/state.json"),
            qotd_mode=_qotd_mode(os.getenv("QOTD_MODE", "auto")),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            dry_run=dry_run,
            scheduler_interval_seconds=max(
                15, int(os.getenv("SCHEDULER_INTERVAL_SECONDS", "60"))
            ),
        )
