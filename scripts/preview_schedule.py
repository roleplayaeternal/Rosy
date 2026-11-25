from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from amity_engagement.content_store import ContentStore


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Preview deterministic QOTD selections")
    parser.add_argument("start", help="Start date, YYYY-MM-DD")
    parser.add_argument("--days", type=int, default=14, help="Number of days to show")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    store = ContentStore(
        ROOT / "amity_engagement" / "content" / "qotd_worldbuilding.json",
        ROOT / "amity_engagement" / "content" / "art_prompts.json",
        character_qotd_path=ROOT / "amity_engagement" / "content" / "qotd_characters.json",
        strict=True,
    )
    current = date.fromisoformat(args.start)
    for _ in range(max(args.days, 1)):
        prompt = store.qotd_for_date(current)
        priority = " priority" if prompt.priority else ""
        print(f"{current.isoformat()}  {prompt.category}{priority}  {prompt.prompt_id}")
        print(f"  {prompt.text}")
        current += timedelta(days=1)


if __name__ == "__main__":
    main()
