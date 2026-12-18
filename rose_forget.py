"""Remove one person's Rosehaven security records on request.

Usage (from /home/aeternal/repos/Rosy):
    python rose_forget.py 123456789012345678          # show what is stored, then ask to confirm
    python rose_forget.py 123456789012345678 --check  # only show what is stored
    python rose_forget.py 123456789012345678 --yes    # remove without the prompt

Safe to run while Rosy is running. It removes the account's profile (usernames,
visit counters, hashed network and browser identifiers, last browser details),
every potential-alt flag that names the account, and its pending receipts.
It never prints hashes or other people's data. Discord messages that were already
posted (for example earlier alt alerts) are not touched; delete those in Discord.
"""
import os
import sys
import time
from pathlib import Path

import rosy_security as security

HERE = Path(__file__).resolve().parent


def when(ts):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ts)) if ts else "-"


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    flags = {a for a in argv if a.startswith("--")}
    if len(args) != 1 or not security.USER_RE.fullmatch(args[0]) or flags - {"--yes", "--check"}:
        print(__doc__.strip())
        return 2
    uid = args[0]
    try:
        from dotenv import load_dotenv
        load_dotenv(HERE / ".env")
    except ImportError:
        pass
    directory = Path(os.getenv("ROSE_AUDIT_DIR", str(HERE / "rosehaven_security")))
    if not (directory / "account_profiles.json").exists():
        print("No Rosehaven security records exist yet in", directory)
        return 0
    store = security.AuditStore(directory)
    found = store.lookup(uid)
    if not found["profile"] and not found["flags"] and not found["receipts"]:
        print("Nothing is stored for Discord ID", uid)
        return 0
    print("Stored for Discord ID", uid)
    print("  usernames seen:   ", ", ".join(found["usernames"]) or "-")
    print("  first / last seen:", when(found["first_seen"]), "/", when(found["last_seen"]))
    print("  visits / submits: ", found["visits"], "/", found["submissions"])
    print("  alt-review flags: ", found["flags"])
    if "--check" in flags:
        return 0
    if "--yes" not in flags:
        answer = input("Type the Discord ID again to permanently remove these records: ").strip()
        if answer != uid:
            print("Not removed.")
            return 1
    removed = store.forget(uid)
    print("Removed: profile=%s, flags=%d, receipts=%d" % (
        "yes" if removed["profile"] else "no", removed["flags"], removed["receipts"]))
    print("Note: alerts already posted in Discord are not affected; delete those there if needed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
