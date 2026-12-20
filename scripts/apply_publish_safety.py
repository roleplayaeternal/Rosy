#!/usr/bin/env python3
"""Add the publish-safety hooks to rosehaven_extension.py in place.

Safe on a copy with local edits: it only inserts two small marked blocks at
anchors, keeps everything else byte-for-byte, writes a timestamped backup
next to the file first, and does nothing if the hooks are already there.

Usage: python scripts/apply_publish_safety.py [path/to/rosehaven_extension.py]
"""
from __future__ import annotations

import py_compile
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

MARK = "ROSY-PUBLISH-SAFETY"
PUBLISH_DEF = "    async def publish(interaction: discord.Interaction, file: discord.Attachment,"
PLAN_LINE = "plan, full = service.prepare_plan(doc, channel=channel, phase=phase)\n"
HOOK_PUBLISH = (
    "{i}# {mark}: ask before reusing or overwriting earlier posts for this pass.\n"
    "{i}import rosy_publish_safety\n"
    "{i}if not await rosy_publish_safety.confirm_publish(service, interaction, doc, plan,\n"
    "{i}        file_name=getattr(file, \"filename\", \"\"), channel=channel, phase=phase):\n"
    "{i}    return\n"
    "{i}plan, full = service.prepare_plan(doc, channel=channel, phase=phase)\n"
)
INSTALL_ANCHORS = ("    # Rosy server manager extension hook\n", "    return service\n")
RESUME_DEF = "    async def publish_resume(interaction: discord.Interaction"
MISSING_LINE = "missing = [key for key in job.get(\"required_bindings\", [])\n"
AUTO_MARK = "ROSY-AUTO-BIND"
HOOK_RESUME = (
    "{i}# {mark}: link the YAGPDB message posted at this checkpoint automatically.\n"
    "{i}import rosy_publish_safety\n"
    "{i}job = await rosy_publish_safety.auto_bind(service, job)\n"
)
HOOK_INSTALL = (
    "    # {mark}: posted-links ledger, reset archiving and /publish_export.\n"
    "    import rosy_publish_safety\n"
    "    rosy_publish_safety.install(client, guild_id, service)\n"
)


def patch_resume(text: str) -> str:
    start = text.find(RESUME_DEF)
    if start < 0:
        raise SystemExit("Could not find the /publish_resume command; no changes made.")
    at = text.find(MISSING_LINE, start)
    nxt = text.find("\n    async def ", start + len(RESUME_DEF))
    if at < 0 or (nxt >= 0 and at > nxt):
        raise SystemExit("Could not find the binding check inside /publish_resume; no changes made.")
    line_start = text.rfind("\n", 0, at) + 1
    indent = text[line_start:at]
    if indent.strip():
        raise SystemExit("Unexpected layout in /publish_resume; no changes made.")
    return text[:line_start] + HOOK_RESUME.format(i=indent, mark=AUTO_MARK) + text[line_start:]


def patch(text: str) -> str:
    """Add whichever hooks are missing (each has its own marker)."""
    if MARK in text and AUTO_MARK in text:
        raise SystemExit("Hooks already present; nothing to do.")
    if MARK in text:
        return patch_resume(text)
    text = patch_resume(text) if AUTO_MARK not in text else text
    start = text.find(PUBLISH_DEF)
    if start < 0:
        raise SystemExit("Could not find the /publish command definition; no changes made.")
    at = text.find(PLAN_LINE, start)
    nxt = text.find("\n    async def ", start + len(PUBLISH_DEF))
    if at < 0 or (nxt >= 0 and at > nxt):
        raise SystemExit("Could not find prepare_plan inside /publish; no changes made.")
    line_start = text.rfind("\n", 0, at) + 1
    indent = text[line_start:at]
    if indent.strip():
        raise SystemExit("Unexpected layout around prepare_plan; no changes made.")
    end = at + len(PLAN_LINE)
    text = text[:end] + HOOK_PUBLISH.format(i=indent, mark=MARK) + text[end:]

    reg = text.find("def register_rosehaven(")
    for anchor in INSTALL_ANCHORS:
        pos = text.find(anchor, reg)
        if reg >= 0 and pos >= 0:
            if anchor.strip() == "return service":
                pos = text.rfind(anchor)
            return text[:pos] + HOOK_INSTALL.format(mark=MARK) + text[pos:]
    raise SystemExit("Could not find the end of register_rosehaven; no changes made.")


def main() -> None:
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "rosehaven_extension.py").resolve()
    original = target.read_text(encoding="utf-8")
    patched = patch(original)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = target.with_name(f"{target.name}.before-publish-safety-{stamp}")
    shutil.copy2(target, backup)
    tmp = target.with_name(target.name + ".publish-safety.tmp")
    tmp.write_text(patched, encoding="utf-8")
    try:
        py_compile.compile(str(tmp), doraise=True)
    except py_compile.PyCompileError as exc:
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"Patched file does not compile; original left untouched.\n{exc}")
    tmp.replace(target)
    print(f"Patched {target}\nBackup: {backup}")


if __name__ == "__main__":
    main()
