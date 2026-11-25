#!/usr/bin/env python3
"""Repair Rosehaven title/hero images, horizontal banners, and index dividers.

The source Google Doc uses a linked square cover in its decorative title and a
separate raw RH_*_Header.png URL for the horizontal banner. The old manifest
embedded the banner in the title and never embedded the square cover. This
script puts the title's image into its opening embed, then posts the horizontal
banner as the next image message (only when distinct). It also enables the
publisher's optional automatic divider immediately before generated indexes.

Run with Rosy stopped, from the bot folder:
    py scripts\\fix_hero_images_and_index_dividers.py --dry-run
    py scripts\\fix_hero_images_and_index_dividers.py

Preserves all destination configuration, forum tags, checkpoint bindings,
body content, images in other positions, and all published-state files.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

DEFAULT_FILE = Path('publication/rosehaven_publication_full_from_live_policies.json')
IMAGE_LINK = re.compile(r'\]\((https?://[^)<>\s]+\.(?:png|jpe?g|webp)(?:\?[^)<>\s]*)?)\)', re.I)
DIVIDER_ASSET = 'image_06'
KNOWN_TIERS_BANNER = ('https://cdn.discordapp.com/attachments/1196381500342550629/'
                      '1570721916883570698/RH_Tiers_Header.png')


def transform(doc: dict) -> tuple[dict, dict]:
    if doc.get('schema_version') != 1 or not isinstance(doc.get('resources'), list):
        raise ValueError('Not a Rosehaven publication schema v1 document')
    assets = doc.get('assets')
    if not isinstance(assets, dict):
        raise ValueError('Missing assets map')
    settings = doc.get('settings')
    if not isinstance(settings, dict):
        raise ValueError('Missing settings object')
    if not str(assets.get(DIVIDER_ASSET, '')).split('?')[0].endswith('/RH_Divider.png'):
        raise ValueError('image_06 must be RH_Divider.png; refusing to substitute unrelated art')
    old_index_asset = settings.get('index_divider_asset')
    if old_index_asset not in (None, DIVIDER_ASSET):
        raise ValueError(f'Unexpected index divider asset: {old_index_asset}')
    settings['index_divider_asset'] = DIVIDER_ASSET
    changes = {'title_embeds_corrected': [], 'horizontal_banners_inserted': [],
               'already_correct': [], 'index_divider_enabled': old_index_asset != DIVIDER_ASSET}
    for resource in doc['resources']:
        rid = resource['id']
        blocks = resource.get('blocks', [])
        if not blocks or blocks[0].get('type') != 'title':
            raise ValueError(f'{rid}: expected styled title as first block')
        title = blocks[0]
        match = IMAGE_LINK.search(title.get('text', ''))
        if not match:
            raise ValueError(f'{rid}: styled opening title has no plain linked image URL')
        hero_url = match.group(1)
        old_asset = title.get('embed_asset')
        if old_asset is not None and old_asset not in assets:
            raise ValueError(f'{rid}: existing embed asset is missing: {old_asset}')
        old_url = assets.get(old_asset)
        # Reuse an asset ID if the hero has already been defined.
        hero_asset = next((key for key, url in assets.items() if url == hero_url), None)
        if not hero_asset:
            hero_asset = 'hero_' + rid.replace('-', '_')
            if hero_asset in assets and assets[hero_asset] != hero_url:
                raise ValueError(f'{rid}: {hero_asset} points to another image')
            assets[hero_asset] = hero_url
        if old_url != hero_url:
            title['embed_asset'] = hero_asset
            changes['title_embeds_corrected'].append(rid)
            # The old embed is the horizontal banner. It must be its own
            # message immediately after the square opening image, not the
            # opening embed.
            if old_asset:
                next_block = blocks[1] if len(blocks) > 1 else None
                if not (next_block and next_block.get('type') == 'image' and
                        assets.get(next_block.get('asset')) == old_url):
                    banner_id = 'horizontal-header-banner'
                    if any(b.get('id') == banner_id for b in blocks):
                        raise ValueError(f'{rid}: {banner_id} already exists in an unexpected position')
                    blocks.insert(1, {'type': 'image', 'id': banner_id, 'asset': old_asset})
                    changes['horizontal_banners_inserted'].append(rid)
        else:
            # Tier had a square embed already, but earlier versions omitted
            # its separate horizontal header.
            if rid == 'moderation-tiers':
                existing = next((b for b in blocks if b.get('id') == 'tiers-header-banner'), None)
                if existing is None:
                    asset = 'tiers_horizontal_header'
                    if assets.get(asset, KNOWN_TIERS_BANNER) != KNOWN_TIERS_BANNER:
                        raise ValueError(f'{rid}: tiers_horizontal_header unexpectedly changed')
                    assets[asset] = KNOWN_TIERS_BANNER
                    blocks.insert(1, {'type': 'image', 'id': 'tiers-header-banner', 'asset': asset})
                    changes['horizontal_banners_inserted'].append(rid)
                elif (blocks.index(existing) != 1 or existing.get('type') != 'image' or
                      assets.get(existing.get('asset')) != KNOWN_TIERS_BANNER):
                    raise ValueError(f'{rid}: existing tiers horizontal header is invalid')
            changes['already_correct'].append(rid)
    return doc, changes


def verify(doc: dict) -> tuple[object, list[str]]:
    # Must use the matching updated core; otherwise the index dividers will
    # silently be omitted in the live plan despite being present in the JSON.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from rosehaven_core import compile_plan

    plan = compile_plan(doc, verify_links=True)
    if plan.issues or plan.warnings:
        raise ValueError(f'Publication compilation failed: issues={plan.issues[:8]!r}; warnings={plan.warnings[:8]!r}')
    keys = [s.key for s in plan.steps]
    expects = 0
    for r in doc['resources']:
        rid = r['id']
        title = r['blocks'][0]
        m = IMAGE_LINK.search(title['text'])
        step = next((s for s in plan.steps if s.key == f'{rid}.title.0'), None)
        if step is None or not m or step.embed_url != m.group(1):
            raise ValueError(f'{rid}: opening title image is not the linked square hero')
        if r.get('make_index'):
            index_key = f'{rid}.index.0'
            if index_key not in keys:
                raise ValueError(f'{rid}: missing generated index')
            pos = keys.index(index_key)
            if not pos or keys[pos - 1] != f'{rid}.index-divider.0':
                raise ValueError(f'{rid}: missing divider immediately before index')
            expects += 1
    if keys[:3] != ['moderation-tiers.title.0', 'moderation-tiers.tiers-header-banner.0',
                    'moderation-tiers.body-intro-01.0']:
        raise ValueError(f'Unexpected Tier opening: {keys[:3]!r}')
    if keys.index('moderation-tiers.footer.art-01.0') > keys.index('partnerships-advertising.title.0'):
        raise ValueError('Moderation Tiers footer would be delayed past the next document')
    if any(d.get('create_thread', {}).get('pin') for d in doc['destinations'].values()):
        raise ValueError('One or more forum destinations still auto-pin threads')
    if sum(s.kind == 'pause' for s in plan.steps) != 8:
        raise ValueError('Unexpected YAGPDB checkpoint count; publication may have changed')
    if 'commissions' in doc.get('destinations', {}):
        raise ValueError('Obsolete Commissions destination has reappeared')
    return plan, keys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--file', type=Path, default=DEFAULT_FILE)
    args = parser.parse_args()
    path = args.file
    if not path.exists():
        parser.error(f'Publication file not found: {path}')
    original = path.read_bytes()
    document = json.loads(original.decode('utf-8-sig'))
    before_dest = json.dumps(document.get('destinations'), sort_keys=True)
    before_man = json.dumps(document.get('manual_links'), sort_keys=True)
    previous = json.loads(json.dumps(document, ensure_ascii=False))
    result, changes = transform(document)
    if json.dumps(result.get('destinations'), sort_keys=True) != before_dest:
        raise ValueError('Destination settings or forum tags would change; aborting')
    if json.dumps(result.get('manual_links'), sort_keys=True) != before_man:
        raise ValueError('Manual YAGPDB links would change; aborting')
    for a, b in zip(previous['resources'], result['resources']):
        if a['id'] != b['id'] or a.get('footer') != b.get('footer'):
            raise ValueError('Resources or footers changed unexpectedly')
        base_body = [(x['id'], x.get('text')) for x in a['blocks'] if x.get('type') in ('heading','text','body')]
        result_body = [(x['id'], x.get('text')) for x in b['blocks'] if x.get('type') in ('heading','text','body')]
        if base_body != result_body:
            raise ValueError(f'{a["id"]}: rule text changed unexpectedly')
    plan, _ = verify(result)
    print('Title embeds corrected:', len(changes['title_embeds_corrected']))
    print('Horizontal banners inserted:', len(changes['horizontal_banners_inserted']))
    print('Generated indexes with dividers:', sum(r.get('make_index', False) for r in result['resources']))
    print('Total publication messages:', plan.message_count)
    print('YAGPDB checkpoints:', sum(s.kind == 'pause' for s in plan.steps))
    print('Compilation issues/warnings: 0')
    output = (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if output == original:
        print('Already up to date - no files changed')
        return 0
    if args.dry_run:
        print('PREVIEW ONLY - no files changed')
        return 0
    backup = path.with_name(f'{path.stem}.before-full-hero-index-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json')
    if backup.exists():
        raise FileExistsError(f'Backup collision: {backup}')
    backup.write_bytes(original)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_bytes(output)
    tmp.replace(path)
    print('Backup:', backup)
    print('Updated:', path)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, json.JSONDecodeError, AssertionError) as exc:
        sys.exit(f'NO CHANGES APPLIED: {exc}')
