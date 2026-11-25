"""Offline validation of the bundled Rosehaven publication manifest.

This script never logs in or posts to Discord. Live tag/permissions validation
requires /publish_preview after the bot starts.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from rosehaven_core import compile_plan  # noqa: E402

def main() -> int:
    manifest = ROOT / "publication" / "rosehaven_publication_full_from_live_policies.json"
    if not manifest.exists():
        manifest = ROOT / "publication" / "rosehaven_publication_example.json"
        print("Validating bundled example; private publication manifest is not included.")
    document = json.loads(manifest.read_text(encoding="utf-8"))
    plan = compile_plan(document, verify_links=False)
    pauses = sum(step.kind == "pause" for step in plan.steps)
    print(f"Resources: {len(document['resources'])}")
    print(f"Destinations: {len(document['destinations'])}")
    print(f"Planned messages: {plan.message_count}")
    print(f"YAGPDB checkpoints: {pauses}")
    print(f"Errors: {len(plan.issues)}; warnings: {len(plan.warnings)}")
    if plan.issues:
        for issue in plan.issues:
            print(f"ERROR: {issue}", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
