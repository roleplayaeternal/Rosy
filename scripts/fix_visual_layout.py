#!/usr/bin/env python3
"""Fix Rosehaven hero placement, divider spacing and Markdown in the JSON.

Run while Rosy is stopped, from the RosehavenBot root:
    py scripts/fix_visual_layout.py --dry-run
    py scripts/fix_visual_layout.py

Does not overwrite configured forum tags, remove publications, or touch YAGPDB.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import re
import sys
from pathlib import Path

DEFAULT = Path('publication/rosehaven_publication_full_from_live_policies.json')
TIER_IMAGE = ('https://cdn.discordapp.com/attachments/'
              '1196381500342550629/1575218918539272373/tiers.png')
ANGLE_LINK = re.compile(r'\]\(<(https?://[^>\n]+)>\)')


def _bulletize_lines(text: str) -> str:
    """Precisely format the two verified unmarked lists in Moderation Tiers."""
    intro = 'Mitigating factors may reduce an offense by **at most one tier**. Examples:\n\n'
    boundary = '\n\nRepeated violations while under the influence'
    if intro in text and boundary in text:
        start, later = text.split(intro, 1)
        body, after = later.split(boundary, 1)
        body = '\n'.join((line if line.startswith('- ') or not line.strip() else '- ' + line.rstrip())
                         for line in body.split('\n'))
        text = start + intro + body + boundary + after
    intro = ('Aggravating factors may increase severity. Staff may use **one tier per '
             'aggravating factor** as a guide, adjusting for the seriousness of each factor. Examples:\n\n')
    if intro in text:
        before, tail = text.split(intro, 1)
        # End-of-introduction list, already verified in latest source.
        if '\n\n' in tail:
            body, after = tail.split('\n\n', 1)
            suffix = '\n\n' + after
        else:
            body, suffix = tail, ''
        body = '\n'.join((line if line.startswith('- ') or not line.strip() else '- ' + line.rstrip())
                         for line in body.split('\n'))
        text = before + intro + body + suffix
    return text


def transform(document: dict) -> tuple[dict, dict]:
    if document.get('schema_version') != 1 or not isinstance(document.get('resources'), list):
        raise ValueError('Not a Rosehaven schema_version 1 publication JSON')
    if 'image_08' not in document.get('assets', {}):
        raise ValueError('Tiers image slot image_08 was not found')
    old_assets = dict(document['assets'])
    document['assets']['image_08'] = TIER_IMAGE
    changed_resources: list[str] = []
    updated_links = 0
    removed_dividers = 0
    hero_reordered = 0
    for resource in document['resources']:
        rid = resource.get('id')
        blocks = resource.get('blocks')
        if not isinstance(blocks, list) or not blocks:
            raise ValueError(f'{rid}: empty resource blocks')
        snapshot = json.dumps(blocks, ensure_ascii=False, sort_keys=True)
        # Move the actual header asset to the first forum-post message, with the
        # styled text heading immediately after it. Keep all original IDs.
        first_heading = next((i for i,b in enumerate(blocks)
                              if b.get('type') == 'heading' and
                              b.get('text','').lstrip().startswith('## ')), len(blocks))
        titles = [b for b in blocks if b.get('type') == 'title']
        if len(titles) != 1:
            raise ValueError(f'{rid}: expected exactly one title block')
        title = titles[0]
        header_images = [b for b in blocks[:first_heading] if b.get('type') == 'image']
        if len(header_images) != 1:
            raise ValueError(f'{rid}: expected exactly one header image before first ## heading; '
                             f'found {len(header_images)}')
        image = header_images[0]
        if image.get('asset') not in document['assets']:
            raise ValueError(f'{rid}: unknown header asset {image.get("asset")}')
        if blocks[0] is not image or blocks[1] is not title:
            blocks.remove(image)
            blocks.remove(title)
            blocks[0:0] = [image,title]
            hero_reordered += 1
        # The first ## section follows the document's introduction without a
        # decorative divider; later ## sections retain theirs.
        first_head = next((b for b in blocks if b.get('type') == 'heading' and
                           b.get('text','').lstrip().startswith('## ')), None)
        if first_head:
            divid = f'divider-before-{first_head["id"]}'
            for j,b in enumerate(blocks):
                if b.get('type') == 'divider' and b.get('id') == divid:
                    del blocks[j]
                    removed_dividers += 1
                    break
        # Normalize only Markdown URL wrappers, not channel mentions/custom emojis.
        for section in (blocks, resource.get('footer', [])):
            for block in section:
                if isinstance(block.get('text'), str):
                    before = block['text']
                    block['text'], count = ANGLE_LINK.subn(r'](\1)', before)
                    updated_links += count
        if isinstance(resource.get('index_title'), str):
            resource['index_title'], count = ANGLE_LINK.subn(r'](\1)', resource['index_title'])
            updated_links += count
        if rid == 'moderation-tiers':
            body = next((b for b in blocks if b.get('id') == 'body-intro-01'), None)
            if not body:
                raise ValueError('moderation-tiers intro missing')
            body['text'] = _bulletize_lines(body['text'])
            title['text'] = title['text'].replace(
                'https://cdn.discordapp.com/attachments/1196381500342550629/1570696700148842536/tiers.png',
                TIER_IMAGE)
        if rid == 'iso-offering':
            checkpoint = next((b for b in blocks if b.get('id') == 'yagpdb-checkpoint'), None)
            if checkpoint and isinstance(checkpoint.get('message'), str):
                checkpoint['message'] = checkpoint['message'].replace(
                    'Copy that ISO forum-post message URL, then use /publish_bind with key '
                    'yagpdb_iso_offering_post and this job ID, followed by /publish_resume.',
                    'Copy the ISO YAGPDB message URL, run /publish_bind with its message_url '
                    '(key and job_id optional when there is one eligible paused job), '
                    'then run /publish_resume without a job ID.')
        if json.dumps(blocks, ensure_ascii=False, sort_keys=True) != snapshot:
            changed_resources.append(rid)
    return document, {
        'changed_resources': changed_resources,
        'headers_moved': hero_reordered,
        'first_dividers_removed': removed_dividers,
        'angle_links_fixed': updated_links,
        'tier_hero_changed': old_assets['image_08'] != TIER_IMAGE,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', type=Path, default=DEFAULT)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    path = args.file.resolve()
    original = path.read_bytes()
    data = json.loads(original.decode('utf-8-sig'))
    original_destinations = json.dumps(data['destinations'], sort_keys=True)
    transformed, stats = transform(data)
    if json.dumps(transformed['destinations'], sort_keys=True) != original_destinations:
        raise ValueError('Destination configuration was unexpectedly changed; refusing to save')
    # Publisher core is located at bot root, the parent of scripts/.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from rosehaven_core import compile_plan
    plan = compile_plan(transformed, verify_links=True)
    if plan.issues or plan.warnings:
        raise ValueError(f'Publisher compilation failed: {plan.issues[:8]} / warnings: {plan.warnings[:5]}')
    print('Visual changes:', stats)
    print('Resources:', len(transformed['resources']))
    print('Planned messages:', plan.message_count)
    print('YAGPDB checkpoints:', sum(step.kind == 'pause' for step in plan.steps))
    if args.dry_run:
        print('PREVIEW ONLY - no files changed.')
        return
    result = (json.dumps(transformed, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if original == result:
        print('Already up to date.')
        return
    timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = path.with_name(f'{path.stem}.before-hero-layout-{timestamp}.json')
    if backup.exists():
        raise ValueError(f'Backup already exists; rerun after waiting or move it: {backup}')
    backup.write_bytes(original)
    temp = path.with_name(path.name + '.tmp')
    temp.write_bytes(result)
    temp.replace(path)
    print('Backup:', backup)
    print('Updated:', path)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        sys.exit(f'No changes applied: {exc}')
