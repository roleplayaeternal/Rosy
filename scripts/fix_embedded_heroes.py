#!/usr/bin/env python3
"""Make each Rosehaven forum opening post a linked title with an image embed.

Also disable automatic pinning, and stream indexes/footers as soon as their
links are resolved (rather than waiting for every resource's body to finish).
Preserves existing forum tag IDs, policy prose, the ISO/Commissions merge,
YAGPDB bindings, and every destination channel ID.

Run with Rosy stopped:
    py scripts/fix_embedded_heroes.py --dry-run
    py scripts/fix_embedded_heroes.py
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

DEFAULT_FILE = Path('publication/rosehaven_publication_full_from_live_policies.json')
ANGLE_LINK = re.compile(r'\]\(<(https?://[^>\n]+)>\)')


def transform(doc: dict) -> tuple[dict, dict]:
    if doc.get('schema_version') != 1 or not isinstance(doc.get('resources'), list):
        raise ValueError('Not a Rosehaven schema_version 1 publication JSON')
    assets = doc.get('assets', {})
    if not isinstance(assets, dict):
        raise ValueError('Publication assets are missing')
    stats = {'heroes_embedded': [], 'pins_disabled': [], 'angle_links_normalized': 0,
             'first_dividers_removed': [], 'streaming_navigation_enabled': False}
    doc.setdefault('settings', {})
    if not doc['settings'].get('finish_documents_as_you_go'):
        doc['settings']['finish_documents_as_you_go'] = True
        stats['streaming_navigation_enabled'] = True

    for dest_id, dest in doc.get('destinations', {}).items():
        settings = dest.get('create_thread')
        if isinstance(settings, dict) and settings.get('pin') is not False:
            settings['pin'] = False
            stats['pins_disabled'].append(dest_id)

    for resource in doc['resources']:
        rid = resource.get('id')
        blocks = resource.get('blocks')
        if not isinstance(blocks, list):
            raise ValueError(f'{rid}: missing body blocks')
        title_blocks = [b for b in blocks if b.get('type') == 'title']
        if len(title_blocks) != 1:
            raise ValueError(f'{rid}: expected exactly one title')
        title = title_blocks[0]
        first_h2 = next((i for i, b in enumerate(blocks)
                         if b.get('type') == 'heading' and b.get('text', '').lstrip().startswith('## ')),
                        len(blocks))
        potential = [b for b in blocks[:first_h2] if b.get('type') == 'image']
        if title.get('embed_asset'):
            if potential:
                raise ValueError(f'{rid}: embedded hero already exists but separate image block remains')
            if title['embed_asset'] not in assets:
                raise ValueError(f'{rid}: embedded asset not in JSON')
            if blocks[0] is not title:
                blocks.remove(title)
                blocks.insert(0, title)
        else:
            if len(potential) != 1:
                raise ValueError(f'{rid}: expected exactly one opening header image; found {len(potential)}')
            image = potential[0]
            asset_id = image.get('asset')
            if asset_id not in assets:
                raise ValueError(f'{rid}: header image {asset_id} is not an available asset')
            blocks.remove(image)
            blocks.remove(title)
            title['embed_asset'] = asset_id
            blocks.insert(0, title)
            stats['heroes_embedded'].append(rid)

        if first_h2 < len(blocks) or any(b.get('type') == 'heading' for b in blocks):
            first_heading = next((b for b in blocks if b.get('type') == 'heading'
                                  and b.get('text', '').lstrip().startswith('## ')), None)
            if first_heading:
                unwanted = 'divider-before-' + first_heading['id']
                for b in list(blocks):
                    if b.get('type') == 'divider' and b.get('id') == unwanted:
                        blocks.remove(b)
                        stats['first_dividers_removed'].append(rid)
                        break

        for section in (blocks, resource.get('footer', [])):
            for block in section:
                if isinstance(block.get('text'), str):
                    block['text'], n = ANGLE_LINK.subn(r'](\1)', block['text'])
                    stats['angle_links_normalized'] += n
        # The Staff Manual used a styled but unlinked title; use the same
        # embedded header asset as its ordinary Markdown hyperlink target.
        if rid == 'staff-overview' and '](' not in title.get('text', ''):
            old = '***__𝙍𝙤𝙨𝙚𝙝𝙖𝙫𝙚𝙣 𝙎𝙩𝙖𝙛𝙛 𝙈𝙖𝙣𝙪𝙖𝙡__***'
            new = ('***__[𝙍𝙤𝙨𝙚𝙝𝙖𝙫𝙚𝙣 𝙎𝙩𝙖𝙛𝙛 𝙈𝙖𝙣𝙪𝙖𝙡]('
                   + assets[title['embed_asset']] + ')__***')
            if old not in title['text']:
                raise ValueError('Unrecognized Staff Manual title; refusing unsafe link rewrite')
            title['text'] = title['text'].replace(old, new, 1)

        if isinstance(resource.get('index_title'), str):
            resource['index_title'], n = ANGLE_LINK.subn(r'](\1)', resource['index_title'])
            stats['angle_links_normalized'] += n

    return doc, stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', type=Path, default=DEFAULT_FILE)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    path = args.file.resolve()
    original = path.read_bytes()
    data = json.loads(original.decode('utf-8-sig'))
    old_dest = {k: (v.get('channel_id'), v.get('forum_id'), v.get('thread_id'),
                    tuple(v.get('create_thread', {}).get('tag_ids', [])))
                for k,v in data['destinations'].items()}
    new_data, stats = transform(data)
    new_dest = {k: (v.get('channel_id'), v.get('forum_id'), v.get('thread_id'),
                    tuple(v.get('create_thread', {}).get('tag_ids', [])))
                for k,v in new_data['destinations'].items()}
    if old_dest != new_dest:
        raise ValueError('Unexpected change to destination ID or forum tags: refusing update')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from rosehaven_core import compile_plan
    plan = compile_plan(new_data, verify_links=True)
    if plan.issues or plan.warnings:
        raise ValueError('Publication did not validate: ' + repr((plan.issues[:10], plan.warnings[:5])))
    print('Embedded opening images updated:', len(stats['heroes_embedded']))
    print('Automatic forum pinning disabled:', len(stats['pins_disabled']))
    print('First-section dividers removed:', len(stats['first_dividers_removed']))
    print('Resources:', len(new_data['resources']))
    print('Publisher messages:', plan.message_count)
    print('YAGPDB checkpoints:', sum(s.kind == 'pause' for s in plan.steps))
    print('Zero compilation errors/warnings.')
    if args.dry_run:
        print('DRY RUN - no files changed.')
        return
    result = (json.dumps(new_data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if result == original:
        print('Already up to date.')
        return
    backup = path.with_name(f'{path.stem}.before-embedded-heroes-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json')
    if backup.exists():
        raise ValueError('Backup already exists: ' + str(backup))
    backup.write_bytes(original)
    temp = path.with_name(path.name + '.tmp')
    temp.write_bytes(result)
    temp.replace(path)
    print('Backup:', backup)
    print('Updated:', path)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, FileNotFoundError, KeyError, json.JSONDecodeError, OSError) as exc:
        sys.exit(f'No changes applied: {exc}')
