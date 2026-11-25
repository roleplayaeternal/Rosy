from datetime import date, timedelta
from pathlib import Path

from amity_engagement.content_store import ContentStore


def test_checked_in_content_is_complete():
    root = Path(__file__).resolve().parents[1]
    store = ContentStore(
        root / "amity_engagement" / "content" / "qotd_worldbuilding.json",
        root / "amity_engagement" / "content" / "art_prompts.json",
        character_qotd_path=root / "amity_engagement" / "content" / "qotd_characters.json",
        strict=True,
    )

    current = date(2026, 1, 1)
    end = date(2026, 12, 31)
    seen = 0
    categories = set()
    while current <= end:
        world = store.qotd_for_date(current, category="worldbuilding")
        character = store.qotd_for_date(current, category="character")
        selected = store.qotd_for_date(current, category="auto")
        assert world.text.strip()
        assert character.text.strip()
        assert selected.text.strip()
        categories.add(selected.category)
        seen += 1
        current += timedelta(days=1)
    assert seen == 365
    assert categories == {"character", "worldbuilding"}

    for month in range(1, 13):
        art = store.art_for_month(month)
        assert art.monthly_prompt.strip()
        assert len(art.trends) >= 1
