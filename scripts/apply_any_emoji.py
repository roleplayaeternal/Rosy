#!/usr/bin/env python3
"""Let Rosy's publisher resolve any custom emoji name, not only :rh...: ones.

Before: only shortcodes starting with "rh" (like :rhredrose:) were turned into
Discord emoji markup. Anything else (like :MythOSPremium:) was ignored, passed
preview, and showed up as literal text.

After:
- Any :name: that looks like a Discord emoji name (2-32 letters, digits or
  underscores) is resolved, upper case included.
- Rosy looks in Rosehaven first, then in every other server it is in
  (posting those needs the "Use External Emojis" permission).
- If the exact name is not found, a unique case-insensitive match is used.
- Unknown names block preview/publish with a clear message, so nothing ever
  posts as raw :name: text. Write \\:name: to keep colon text on purpose.
- Full <:name:id> / <a:name:id> markup in the JSON still passes through as is.

Safe on copies with local edits: replaces only three exact snippets, keeps
everything else byte-for-byte, writes timestamped backups next to each file,
and does nothing when the marker is already present.

Usage: python scripts/apply_any_emoji.py [repo_dir]
"""
from __future__ import annotations

import py_compile
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

MARK = "ROSY-ANY-EMOJI"

CORE_OLD = (
    '# Guild-specific custom emojis are not interpreted from :name: in bot messages.\n'
    '# Resolve these Rosehaven names to Discord\'s <:name:id> or <a:name:id> markup.\n'
    'CUSTOM_EMOJI = re.compile(r"(?<![<\\w]):(rh[a-z0-9_]+):")\n'
)
CORE_NEW = (
    '# Guild-specific custom emojis are not interpreted from :name: in bot messages.\n'
    '# Resolve these names to Discord\'s <:name:id> or <a:name:id> markup.\n'
    f'# {MARK}: any Discord emoji name (2-32 letters, digits, underscores), not only\n'
    '# rh... names. Write \\:name: to keep plain colon text.\n'
    'CUSTOM_EMOJI = re.compile(r"(?<![<\\w\\\\]):([A-Za-z0-9_]{2,32}):")\n'
)

EXT_DOC_OLD = '        """Resolve guild-local emoji shortcodes; never publish raw :rh...: text.\n'
EXT_DOC_NEW = '        """Resolve custom emoji shortcodes; never publish raw :name: text.\n'

EXT_OLD = (
    '        available = {item.name: item for item in getattr(guild, "emojis", [])}\n'
    '        missing = required - set(available)\n'
    '        if missing:\n'
    '            try:\n'
    '                fetched = await guild.fetch_emojis()\n'
    '                available.update({item.name: item for item in fetched})\n'
    '            except (discord.HTTPException, AttributeError) as exc:\n'
    '                LOGGER.warning("Could not refresh guild emojis: %s", exc)\n'
    '        missing = sorted(required - set(available))\n'
    '        if missing:\n'
    '            return {}, ["Unrecognized Rosehaven custom emoji(s): " +\n'
    '                        ", ".join(f":{name}:" for name in missing) +\n'
    '                        ". Create/restore these emojis on the server, or update their names in the JSON."]\n'
    '        result = {}\n'
    '        for name in sorted(required):\n'
    '            emoji = available[name]\n'
    '            flag = "a" if getattr(emoji, "animated", False) else ""\n'
    '            result[name] = f"<{flag}:{emoji.name}:{emoji.id}>"\n'
    '        return result, []\n'
)
EXT_NEW = (
    f'        # {MARK}: any emoji name; Rosehaven first, then other servers Rosy is in.\n'
    '        available = {item.name: item for item in getattr(guild, "emojis", [])}\n'
    '        missing = required - set(available)\n'
    '        if missing:\n'
    '            try:\n'
    '                fetched = await guild.fetch_emojis()\n'
    '                available.update({item.name: item for item in fetched})\n'
    '            except (discord.HTTPException, AttributeError) as exc:\n'
    '                LOGGER.warning("Could not refresh guild emojis: %s", exc)\n'
    '        external: dict[str, Any] = {}\n'
    '        for item in getattr(self.client, "emojis", None) or []:\n'
    '            if getattr(item, "available", True) and item.name not in available:\n'
    '                external.setdefault(item.name, item)\n'
    '\n'
    '        def find_emoji(name: str) -> Any:\n'
    '            for pool in (available, external):\n'
    '                if name in pool:\n'
    '                    return pool[name]\n'
    '            folded = name.lower()\n'
    '            for pool in (available, external):\n'
    '                hits = [item for key, item in pool.items() if key.lower() == folded]\n'
    '                if len(hits) == 1:\n'
    '                    return hits[0]\n'
    '            return None\n'
    '\n'
    '        found = {name: find_emoji(name) for name in required}\n'
    '        missing = sorted(name for name, item in found.items() if item is None)\n'
    '        if missing:\n'
    '            return {}, ["Unrecognized custom emoji(s): " +\n'
    '                        ", ".join(f":{name}:" for name in missing) +\n'
    '                        ". Rosy checked Rosehaven and every other server it is in. Add the emoji, "\n'
    '                        "fix its name in the JSON, paste its full <:name:id> markup, or write "\n'
    '                        "\\\\:name: if it is meant to be plain text."]\n'
    '        result = {}\n'
    '        for name in sorted(required):\n'
    '            emoji = found[name]\n'
    '            flag = "a" if getattr(emoji, "animated", False) else ""\n'
    '            result[name] = f"<{flag}:{emoji.name}:{emoji.id}>"\n'
    '        return result, []\n'
)


def patch(path: Path, pairs: list[tuple[str, str]], stamp: str) -> None:
    text = path.read_text(encoding="utf-8")
    if MARK in text:
        print(f"{path.name}: already patched")
        return
    for old, _ in pairs:
        if text.count(old) != 1:
            raise SystemExit(f"STOP: {path.name} does not contain the expected code "
                             f"(found {text.count(old)} copies of:\n{old.splitlines()[0]}\n). Nothing changed.")
    for old, new in pairs:
        text = text.replace(old, new, 1)
    backup = path.with_name(f"{path.stem}.backup-{stamp}-any-emoji{path.suffix}")
    shutil.copy2(path, backup)
    path.write_text(text, encoding="utf-8")
    try:
        py_compile.compile(str(path), doraise=True)
    except py_compile.PyCompileError as exc:
        shutil.copy2(backup, path)
        raise SystemExit(f"STOP: {path.name} failed to compile, restored: {exc}")
    print(f"{path.name}: patched (backup {backup.name})")


def main() -> None:
    repo = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    core = repo / "rosehaven_core.py"
    ext = repo / "rosehaven_extension.py"
    # Check both before touching either.
    for path, olds in ((core, [CORE_OLD]), (ext, [EXT_DOC_OLD, EXT_OLD])):
        text = path.read_text(encoding="utf-8")
        if MARK not in text:
            for old in olds:
                if text.count(old) != 1:
                    raise SystemExit(f"STOP: {path.name} does not contain the expected code; nothing changed.")
    ext_text = ext.read_text(encoding="utf-8")
    if MARK not in ext_text and not re.search(r"^from typing import .*\bAny\b", ext_text, re.M):
        raise SystemExit("STOP: rosehaven_extension.py has no typing import for Any; nothing changed.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    patch(core, [(CORE_OLD, CORE_NEW)], stamp)
    patch(ext, [(EXT_DOC_OLD, EXT_DOC_NEW), (EXT_OLD, EXT_NEW)], stamp)


if __name__ == "__main__":
    main()
