"""Copy Amity settings (but not its Discord bot token) into this project's .env.

Usage (from project root):
  python scripts/import_amity_env.py path/to/amity-qotd-art-bot-private.zip

The imported settings remain DISABLED until you explicitly set AMITY_ENABLED=true.
Never print or upload the generated .env; it contains live credentials.
"""
from __future__ import annotations

import argparse
import io
import os
import sys
import zipfile
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
MIGRATE_KEYS = {
    'DISCORD_QOTD_WEBHOOK_URL', 'DISCORD_ART_WEBHOOK_URL',
    'DISCORD_QOTD_ROLE_ID', 'DISCORD_QOTD_OPT_OUT_URL',
    'X_API_KEY', 'X_API_SECRET',
    'X_ACCESS_TOKEN', 'X_ACCESS_TOKEN_SECRET', 'X_USERNAME',
    'X_QOTD_COMMUNITY_ID', 'TZ', 'QOTD_POST_TIME', 'ART_POST_TIME',
    'SCHEDULER_INTERVAL_SECONDS', 'QOTD_MODE', 'LOG_LEVEL',
}
# DISCORD_TOKEN, DISCORD_APPLICATION_ID, DISCORD_PUBLIC_KEY,
# X_CLIENT_ID, X_CLIENT_SECRET, X_BEARER_TOKEN, and prior STATE_PATH
# are intentionally not imported. The new bot's DISCORD_ALLOWED_USER_IDS
# and DRY_RUN safety setting are also preserved instead of copying the old bot's.


def read_settings(path: Path) -> dict[str, str | None]:
    if path.suffix.lower() != '.zip':
        return dict(dotenv_values(path))
    with zipfile.ZipFile(path) as archive:
        files = [name for name in archive.namelist() if name.split('/')[-1] == '.env']
        if len(files) != 1:
            raise ValueError('Expected exactly one .env in the Amity source ZIP')
        text = archive.read(files[0]).decode('utf-8-sig')
        return dict(dotenv_values(stream=io.StringIO(text)))


def write_settings(path: Path, values: dict[str, str | None]) -> None:
    # A deliberately simple canonical .env writer; never prints secret values.
    # Python-dotenv parses JSON-quoted strings, including URLs and spaces.
    import json
    payload = '\n'.join(f'{name}={json.dumps(value or "", ensure_ascii=True)}'
                        for name, value in values.items()) + '\n'
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as output:
        output.write(payload)


def main() -> None:
    parser = argparse.ArgumentParser(description='Privately migrate Amity webhook/X settings to merged Rosehaven bot')
    parser.add_argument('amity_source', type=Path, help='Original private ZIP or its .env file')
    parser.add_argument('--target', type=Path, default=ROOT / '.env')
    args = parser.parse_args()
    if not args.amity_source.is_file():
        parser.error('Amity source does not exist')
    source = read_settings(args.amity_source)
    if args.target.exists():
        target = dict(dotenv_values(args.target))
    else:
        target = dict(dotenv_values(ROOT / '.env.example'))
    # Do not overwrite the Discord bot identity of the combined Rosehaven bot.
    for key in sorted(MIGRATE_KEYS):
        if source.get(key):
            target[key] = source[key]
    target['AMITY_ENABLED'] = 'false'
    # Keep the operator's current allowlist and dry-run safety flag unchanged.
    target.setdefault('DISCORD_ALLOWED_USER_IDS', '1196364781297348732,101444219532513280')
    target.setdefault('DRY_RUN', 'true')
    write_settings(args.target, target)
    print('Amity X/webhook/scheduling configuration migrated; secrets were not printed.')
    print('Retained the combined bot Discord identity; original Discord token NOT imported.')
    print(f'Updated: {args.target}')
    print('NEXT: set DISCORD_BOT_TOKEN and DISCORD_GUILD_ID for the Rosehaven bot.')
    print('NEXT: restore posting history only if the old bot has already posted.')
    print('NEXT: stop the old Amity service and set AMITY_ENABLED=true after review.')


if __name__ == '__main__':
    main()
