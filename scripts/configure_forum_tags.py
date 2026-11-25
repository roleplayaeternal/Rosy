"""Configure required Rosehaven forum-post tags using live Discord channel metadata.

Run from the bot directory: py scripts\\configure_forum_tags.py
No gateway login or bot process is needed. This script only reads Discord
channels and edits the local publication manifest after explicit confirmation.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import requests
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "publication" / "rosehaven_publication_full_from_live_policies.json"
CHANNEL_FORUM = 15
REQUIRE_TAG_FLAG = 1 << 4


class ConfigurationError(RuntimeError):
    pass


def missing_tag_destinations(document: dict[str, Any], *, reconfigure: bool = False) -> dict[str, dict[str, Any]]:
    """Only forum destinations which create a fresh post need configuring."""
    return {
        key: item
        for key, item in document.get("destinations", {}).items()
        if isinstance(item, dict)
        and item.get("type") == "forum"
        and not item.get("thread_id")
        and isinstance(item.get("create_thread"), dict)
        and (reconfigure or not item["create_thread"].get("tag_ids"))
    }


def parse_indices(text: str, count: int) -> list[int]:
    """Parse one or more displayed tag numbers, with no guessing."""
    parts = re.split(r"[,\s]+", text.strip())
    if not parts or parts == [""]:
        raise ConfigurationError("Enter at least one number")
    if len(parts) > 5:
        raise ConfigurationError("Discord allows at most 5 applied tags")
    if not all(part.isdecimal() for part in parts):
        raise ConfigurationError("Enter tag numbers separated by commas (e.g. 1,2)")
    choices = [int(p) for p in parts]
    if not all(1 <= choice <= count for choice in choices):
        raise ConfigurationError(f"Choose a number from 1 to {count}")
    if len(set(choices)) != len(choices):
        raise ConfigurationError("Do not repeat tag numbers")
    return choices


def fetch_forum(session: requests.Session, forum_id: str, guild_id: str) -> dict[str, Any]:
    try:
        response = session.get(f"https://discord.com/api/v10/channels/{forum_id}", timeout=20)
    except requests.RequestException as exc:
        raise ConfigurationError(f"Discord request failed for channel {forum_id}: {exc}") from exc
    if response.status_code != 200:
        try:
            reason = response.json().get("message", "")
        except ValueError:
            reason = ""
        raise ConfigurationError(f"Cannot read forum {forum_id} (HTTP {response.status_code}: {reason}). "
                                 "Check Rosy's View Channel permission and .env token.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise ConfigurationError(f"Discord sent invalid JSON for forum {forum_id}") from exc
    if str(payload.get("id")) != str(forum_id) or str(payload.get("guild_id")) != str(guild_id):
        raise ConfigurationError(f"Forum {forum_id} is not in the expected Discord server")
    if payload.get("type") != CHANNEL_FORUM:
        raise ConfigurationError(f"Destination {forum_id} is not a Discord forum (type={payload.get('type')})")
    if not isinstance(payload.get("available_tags"), list):
        raise ConfigurationError(f"Discord did not return available tags for forum {forum_id}")
    return payload


def configure_tags(document: dict[str, Any], forum_data: dict[str, dict[str, Any]],
                   prompt=input, *, reconfigure: bool = False) -> dict[str, list[str]]:
    """Collect user-chosen tags; returning selections does not mutate document."""
    selections: dict[str, list[str]] = {}
    for key, destination in missing_tag_destinations(document, reconfigure=reconfigure).items():
        data = forum_data[str(destination["forum_id"])]
        required = bool(int(data.get("flags") or 0) & REQUIRE_TAG_FLAG)
        if not required:
            print(f"\n{key}: #{data['name']} does not currently require a tag. Skipping.")
            continue
        tags = data["available_tags"]
        if not tags:
            raise ConfigurationError(f"#{data['name']} requires a tag but has none. "
                                     "Create a suitable tag in Discord's forum settings, then rerun.")
        print(f"\n{key} — #{data['name']} (requires a tag)")
        for number, tag in enumerate(tags, 1):
            qualifier = " [moderated]" if tag.get("moderated") else ""
            print(f"  {number}. {tag['name']}{qualifier} (ID {tag['id']})")
        while True:
            entry = prompt("Select tag number(s), comma-separated; Q cancels: ").strip()
            if entry.lower() in ("q", "quit", "exit"):
                raise ConfigurationError("Canceled; no file was modified")
            try:
                choices = parse_indices(entry, len(tags))
                break
            except ConfigurationError as exc:
                print(f"Invalid choice: {exc}")
        selections[key] = [str(tags[n - 1]["id"]) for n in choices]
    return selections


def save_manifest(manifest: Path, document: dict[str, Any], selections: dict[str, list[str]]) -> None:
    from rosehaven_core import compile_plan  # noqa: import before writing ensures manifest stays valid
    updated = json.loads(json.dumps(document, ensure_ascii=False))
    for key, chosen in selections.items():
        updated["destinations"][key]["create_thread"]["tag_ids"] = chosen
    plan = compile_plan(updated, verify_links=False)
    if plan.issues:
        raise ConfigurationError("Manifest validation failed: " + "; ".join(plan.issues[:3]))
    # An atomic replacement avoids a partially written manifest on interruption.
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", suffix=".json",
                                         prefix=".rosehaven-tags-", dir=manifest.parent, delete=False) as fp:
            temporary = Path(fp.name)
            json.dump(updated, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
        os.replace(temporary, manifest)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST,
                        help="Publication JSON to update (default is the bot's full JSON)")
    parser.add_argument("--list", action="store_true", help="List live tag options; do not change the JSON")
    parser.add_argument("--reconfigure", action="store_true",
                        help="Select new tags for previously configured forums too")
    args = parser.parse_args()
    manifest = args.manifest.resolve()
    try:
        document = json.loads(manifest.read_text(encoding="utf-8"))
        candidates = missing_tag_destinations(document, reconfigure=args.reconfigure)
        if not candidates:
            print("No unconfigured forum destinations. Run /publish_preview in Discord.")
            return 0
        settings = dotenv_values(ROOT / ".env")
        token = os.environ.get("DISCORD_BOT_TOKEN") or settings.get("DISCORD_BOT_TOKEN")
        if not token:
            raise ConfigurationError(f"DISCORD_BOT_TOKEN is missing from {ROOT / '.env'}")
        with requests.Session() as session:
            session.headers.update({"Authorization": f"Bot {token}", "User-Agent": "RosehavenPublisherTagSetup/1.0"})
            forums = {
                str(dest["forum_id"]): fetch_forum(session, str(dest["forum_id"]), str(document["guild_id"]))
                for dest in candidates.values()
            }
        if args.list:
            for key, dest in candidates.items():
                data = forums[str(dest["forum_id"])]
                required = bool(int(data.get("flags") or 0) & REQUIRE_TAG_FLAG)
                print(f"{key}: #{data['name']} — tag required: {required}")
                for tag in data["available_tags"]:
                    print(f"  {tag['name']}: {tag['id']}")
            print("No changes were made.")
            return 0
        selections = configure_tags(document, forums, reconfigure=args.reconfigure)
        if not selections:
            print("No forum tags needed configuring; JSON unchanged.")
            return 0
        print("\nSelections to save:")
        for key, ids in selections.items():
            names = [next(t["name"] for t in forums[str(candidates[key]["forum_id"])]["available_tags"]
                          if str(t["id"]) == chosen) for chosen in ids]
            print(f"  {key}: {', '.join(names)}")
        if input("\nWrite these choices to the publication JSON? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Canceled; JSON unchanged.")
            return 0
        sys.path.insert(0, str(ROOT))
        save_manifest(manifest, document, selections)
        print(f"\nSaved: {manifest}")
        print("Reupload this UPDATED file to /publish_preview; old Discord attachments are not updated.")
        return 0
    except (ConfigurationError, OSError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
