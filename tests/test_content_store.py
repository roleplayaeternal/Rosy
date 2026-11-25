import json
from datetime import date
from pathlib import Path

import pytest

from amity_engagement.content_store import ContentStore, ContentValidationError


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data), encoding="utf-8")


def test_non_strict_store_loads_prompt_and_art(tmp_path: Path):
    qotd = tmp_path / "q.json"
    art = tmp_path / "a.json"
    _write(qotd, {"prompts": {"08-07": {"id": "q", "text": "Question"}}})
    _write(
        art,
        {
            "months": {
                "august": {
                    "id": "art-august",
                    "trends": [
                        {"name": "Smaugust", "description": "Dragons", "prompt": "Draw a dragon"}
                    ],
                    "monthly_prompt_title": "Summer Night",
                    "monthly_prompt": "Draw a summer night",
                }
            }
        },
    )
    store = ContentStore(qotd, art, strict=False)
    assert store.qotd_for_date(date(2026, 8, 7)).text == "Question"
    assert store.qotd_for_date(date(2026, 8, 7)).category == "worldbuilding"
    assert store.art_for_month(8).monthly_prompt_title == "Summer Night"


def test_strict_store_rejects_incomplete_content(tmp_path: Path):
    qotd = tmp_path / "q.json"
    art = tmp_path / "a.json"
    _write(qotd, {"prompts": {}})
    _write(art, {"months": {}})
    with pytest.raises(ContentValidationError):
        ContentStore(qotd, art, strict=True)
