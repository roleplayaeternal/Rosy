from datetime import date
from pathlib import Path

from amity_engagement.content_store import ContentStore


def _store() -> ContentStore:
    root = Path(__file__).resolve().parents[1]
    return ContentStore(
        root / "amity_engagement" / "content" / "qotd_worldbuilding.json",
        root / "amity_engagement" / "content" / "art_prompts.json",
        character_qotd_path=root / "amity_engagement" / "content" / "qotd_characters.json",
        strict=True,
    )


def test_priority_holiday_overrides_rotation():
    store = _store()
    prompt = store.qotd_for_date(date(2026, 7, 4))
    assert prompt.category == "worldbuilding"
    assert prompt.priority is True
    assert prompt.text.startswith("United States Independence Day:")


def test_june_awareness_prompt_overrides_rotation():
    store = _store()
    prompt = store.qotd_for_date(date(2026, 6, 7))
    assert prompt.category == "worldbuilding"
    assert prompt.priority is True
    assert prompt.text.startswith("Pride Month:")


def test_nonpriority_dates_alternate_deterministically():
    store = _store()
    # Jan 1 is priority, so Jan 2 is the first ordinary slot in 2026.
    assert store.qotd_for_date(date(2026, 1, 2)).category == "character"
    assert store.qotd_for_date(date(2026, 1, 3)).category == "worldbuilding"
    assert store.qotd_for_date(date(2026, 1, 4)).category == "character"


def test_year_parity_flips_ordinary_date_category():
    store = _store()
    assert store.qotd_for_date(date(2026, 1, 2)).category == "character"
    assert store.qotd_for_date(date(2027, 1, 2)).category == "worldbuilding"


def test_manual_category_override_is_available():
    store = _store()
    holiday = date(2026, 2, 14)
    assert store.qotd_for_date(holiday, category="character").category == "character"
    assert store.qotd_for_date(holiday, category="worldbuilding").category == "worldbuilding"
