from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal


QotdCategory = Literal["auto", "worldbuilding", "character"]


class ContentValidationError(ValueError):
    pass


@dataclass(frozen=True)
class QotdPrompt:
    prompt_id: str
    text: str
    category: str = "worldbuilding"
    priority: bool = False


@dataclass(frozen=True)
class ArtTrend:
    name: str
    description: str
    prompt: str


@dataclass(frozen=True)
class ArtMonth:
    prompt_id: str
    month: str
    trends: tuple[ArtTrend, ...]
    monthly_prompt_title: str
    monthly_prompt: str


class ContentStore:
    """Loads approved prompt content and performs deterministic QOTD selection.

    The worldbuilding calendar is date-keyed. When a character calendar is also
    configured, non-priority dates alternate between character and worldbuilding
    prompts. Priority worldbuilding dates (holidays/observances and the approved
    June awareness-month prompts) always win.

    The alternation is computed from the calendar, not runtime state. Even years
    begin the non-priority sequence with Character; odd years begin with
    Worldbuilding. This flips which side of the two 365-item calendars is seen on
    ordinary dates in the following year while keeping seasonal date alignment.
    """

    def __init__(
        self,
        qotd_path: Path,
        art_path: Path,
        *,
        character_qotd_path: Path | None = None,
        strict: bool = True,
    ) -> None:
        self.qotd_path = qotd_path
        self.character_qotd_path = character_qotd_path
        self.art_path = art_path
        self.strict = strict
        self._world_qotd = self._load_json(qotd_path)
        self._character_qotd = (
            self._load_json(character_qotd_path) if character_qotd_path else None
        )
        self._art = self._load_json(art_path)
        self._validate()
        self._nonpriority_keys = tuple(
            key
            for key in sorted(self._qotd_items(self._world_qotd))
            if not bool(self._qotd_items(self._world_qotd)[key].get("priority", False))
        )
        self._nonpriority_index = {
            key: index for index, key in enumerate(self._nonpriority_keys)
        }

    @staticmethod
    def _load_json(path: Path) -> dict[str, Any]:
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError as exc:
            raise ContentValidationError(f"Missing content file: {path}") from exc
        except json.JSONDecodeError as exc:
            raise ContentValidationError(f"Invalid JSON in {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ContentValidationError(f"Top-level JSON in {path} must be an object")
        return data

    @staticmethod
    def _qotd_items(data: dict[str, Any]) -> dict[str, Any]:
        return data.get("prompts", data)

    def _validate_qotd_set(self, data: dict[str, Any], name: str) -> None:
        items = self._qotd_items(data)
        if not isinstance(items, dict):
            raise ContentValidationError(f"{name} QOTD prompts must be a JSON object")
        for key, item in items.items():
            if not isinstance(item, dict):
                raise ContentValidationError(f"{name} QOTD {key} must be an object")
            if not item.get("id") or not item.get("text"):
                raise ContentValidationError(f"{name} QOTD {key} requires id and text")
        if self.strict and len(items) != 365:
            raise ContentValidationError(
                f"Strict mode requires 365 {name} QOTDs; found {len(items)}"
            )
        ids = [item["id"] for item in items.values()]
        if len(ids) != len(set(ids)):
            raise ContentValidationError(f"{name} QOTD prompt IDs must be unique")

    def _validate(self) -> None:
        self._validate_qotd_set(self._world_qotd, "worldbuilding")
        if self._character_qotd is not None:
            self._validate_qotd_set(self._character_qotd, "character")

        art_items = self._art.get("months", self._art)
        if not isinstance(art_items, dict):
            raise ContentValidationError("Art months must be a JSON object")
        for month, item in art_items.items():
            if not isinstance(item, dict):
                raise ContentValidationError(f"Art month {month} must be an object")
            for field in ("id", "trends", "monthly_prompt_title", "monthly_prompt"):
                if field not in item:
                    raise ContentValidationError(f"Art month {month} missing {field}")
        if self.strict and len(art_items) != 12:
            raise ContentValidationError(
                f"Strict mode requires 12 art months; found {len(art_items)}"
            )
        art_ids = [item["id"] for item in art_items.values()]
        if len(art_ids) != len(set(art_ids)):
            raise ContentValidationError("Art prompt IDs must be unique")

        if self._character_qotd is not None:
            world_keys = set(self._qotd_items(self._world_qotd))
            character_keys = set(self._qotd_items(self._character_qotd))
            if world_keys != character_keys:
                missing_character = sorted(world_keys - character_keys)
                missing_world = sorted(character_keys - world_keys)
                raise ContentValidationError(
                    "Character/worldbuilding QOTD calendars must use identical date keys. "
                    f"Missing character={missing_character[:5]} missing world={missing_world[:5]}"
                )

    def _prompt_from(self, data: dict[str, Any], key: str, default_category: str) -> QotdPrompt:
        items = self._qotd_items(data)
        try:
            item = items[key]
        except KeyError as exc:
            raise ContentValidationError(f"No {default_category} QOTD configured for {key}") from exc
        return QotdPrompt(
            prompt_id=item["id"],
            text=item["text"],
            category=item.get("category", default_category),
            priority=bool(item.get("priority", False)),
        )

    def qotd_for_date(self, target: date, category: QotdCategory = "auto") -> QotdPrompt:
        key = target.strftime("%m-%d")
        world = self._prompt_from(self._world_qotd, key, "worldbuilding")

        if category == "worldbuilding" or self._character_qotd is None:
            return world
        if category == "character":
            return self._prompt_from(self._character_qotd, key, "character")
        if category != "auto":
            raise ContentValidationError(f"Unknown QOTD category mode: {category}")

        if world.priority:
            return world

        try:
            index = self._nonpriority_index[key]
        except KeyError as exc:
            raise ContentValidationError(f"No QOTD selection slot configured for {key}") from exc

        character_turn = ((target.year + index) % 2 == 0)
        if character_turn:
            return self._prompt_from(self._character_qotd, key, "character")
        return world

    def qotd_category_for_date(self, target: date, category: QotdCategory = "auto") -> str:
        return self.qotd_for_date(target, category=category).category

    def art_for_month(self, month_number: int) -> ArtMonth:
        month_key = date(2000, month_number, 1).strftime("%B").lower()
        items = self._art.get("months", self._art)
        try:
            item = items[month_key]
        except KeyError as exc:
            raise ContentValidationError(f"No art prompt configured for {month_key}") from exc

        trends = tuple(
            ArtTrend(
                name=trend["name"],
                description=trend.get("description", ""),
                prompt=trend["prompt"],
            )
            for trend in item["trends"]
        )
        return ArtMonth(
            prompt_id=item["id"],
            month=month_key,
            trends=trends,
            monthly_prompt_title=item["monthly_prompt_title"],
            monthly_prompt=item["monthly_prompt"],
        )
