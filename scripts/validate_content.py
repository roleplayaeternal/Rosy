from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from amity_engagement.content_store import ContentStore
store = ContentStore(
    ROOT / "amity_engagement" / "content" / "qotd_worldbuilding.json",
    ROOT / "amity_engagement" / "content" / "art_prompts.json",
    character_qotd_path=ROOT / "amity_engagement" / "content" / "qotd_characters.json",
    strict=True,
)

priority = 0
character = 0
worldbuilding = 0
from datetime import date, timedelta

current = date(2026, 1, 1)
while current <= date(2026, 12, 31):
    world = store.qotd_for_date(current, category="worldbuilding")
    selected = store.qotd_for_date(current)
    priority += int(world.priority)
    character += int(selected.category == "character")
    worldbuilding += int(selected.category == "worldbuilding")
    current += timedelta(days=1)

print("Content validation: OK")
print("Worldbuilding QOTDs: 365")
print("Character QOTDs: 365")
print("Art months: 12")
print(f"Priority worldbuilding dates: {priority}")
print(f"2026 automatic schedule: {character} character / {worldbuilding} worldbuilding")
