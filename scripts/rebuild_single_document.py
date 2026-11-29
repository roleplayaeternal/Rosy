"""One-time assisted rebuild of an incorrectly formatted Rosehaven forum document.

This never sends, edits, archives or deletes Discord content. It only clears
local publication bookkeeping for one resource after a backup and an explicit
confirmation, letting /publish create a clean replacement forum post.

Run with Rosy STOPPED, from the bot project's root directory:
    py scripts/rebuild_single_document.py --resource moderation-tiers
    py scripts/rebuild_single_document.py --resource moderation-tiers --apply

The original post remains in Discord until removed manually, after reviewing
its replacement. Published resources outside the target block a reset so
existing document links cannot silently be orphaned.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def proposed_changes(registry: dict, rid: str, destination: str) -> tuple[list[str], list[str], list[str]]:
    messages = registry.get('messages', {})
    anchors = registry.get('anchors', {})
    matches = [key for key, value in messages.items() if value.get('resource') == rid]
    keyed = {key for key in matches}
    old_anchors = [key for key, value in anchors.items()
                   if (key == rid or key.startswith(rid + '.') or
                       value.get('message_key') in keyed)]
    old_destinations = [key for key in registry.get('destinations', {})
                        if key == destination or key == f'{destination}::{rid}']
    return matches, old_anchors, old_destinations


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resource', default='moderation-tiers', help='Exact JSON resource ID')
    parser.add_argument('--apply', action='store_true', help='Clear registry entries after confirmation')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        from dotenv import load_dotenv
        load_dotenv(root / '.env', override=False)
    except ImportError:
        pass
    state = Path(os.getenv('ROSEHAVEN_PUBLICATION_DIRECTORY', 'publication_state'))
    if not state.is_absolute():
        state = (root / state).resolve()
    path = state / 'published-links.json'
    if not path.exists():
        print(f'No publication registry: {path}\nNothing to reset.')
        return 0
    registry = json.loads(path.read_text(encoding='utf-8'))
    manifest = json.loads((root / 'publication' / 'rosehaven_publication_full_from_live_policies.json').read_text(encoding='utf-8'))
    resources = [r for r in manifest['resources'] if r.get('id') == args.resource]
    if len(resources) != 1:
        raise SystemExit(f'Unknown or ambiguous resource {args.resource!r}')
    rid = args.resource
    destination = resources[0]['destination']
    target_keys, anchor_keys, destination_keys = proposed_changes(registry, rid, destination)
    other = [k for k,v in registry.get('messages',{}).items() if v.get('resource') != rid]
    if other:
        raise SystemExit(f'Rebuild blocked: {len(other)} other published messages exist. '
                         'They may link to this document. Review existing links before resetting anything.')
    if not target_keys:
        print(f'No published messages for {rid}; nothing to reset.')
        return 0
    guild_id = registry.get('guild_id', manifest['guild_id'])
    thread = next((registry['destinations'][k].get('thread_id')
                   for k in destination_keys if registry['destinations'][k].get('thread_id')), None)
    print(f'Resource: {rid}\nDestination: {destination}')
    print(f'State file: {path}')
    print(f'Saved messages to clear: {len(target_keys)}')
    print(f'Saved anchor links to clear: {len(anchor_keys)}')
    print(f'Saved forum thread associations to clear: {len(destination_keys)}')
    if thread:
        print(f'Original post (WILL NOT BE DELETED): https://discord.com/channels/{guild_id}/{thread}')
    if not args.apply:
        print('\nPREVIEW ONLY. For the actual bookkeeping reset, rerun with --apply.')
        return 0
    prompt = f'REBUILD {rid}'
    if input(f'Type "{prompt}" to confirm local registry reset: ').strip() != prompt:
        print('Cancelled; registry unchanged.')
        return 1
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = path.with_name(f'published-links.before-{rid}-{stamp}-{uuid4().hex[:6]}.json')
    shutil.copy2(path, backup)
    for key in target_keys:
        del registry['messages'][key]
    for key in anchor_keys:
        del registry['anchors'][key]
    for key in destination_keys:
        del registry['destinations'][key]
    temp = path.with_name(path.name + f'.{uuid4().hex}.tmp')
    temp.write_text(json.dumps(registry, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    os.replace(temp, path)
    print(f'Backup: {backup}')
    print('Bookkeeping reset. Start the bot and publish the corrected JSON.')
    print('Keep the previous Discord forum post until its replacement is verified.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
