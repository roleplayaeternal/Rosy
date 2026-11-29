"""Apply the Rosehaven visual publication update without overwriting forum tag IDs.

The patch is idempotent, keeps all resource body paragraphs and existing
publication destination settings, makes a dated backup, and validates the
result locally before writing anything.

Usage (stop Rosy first):
    py scripts/apply_visual_update.py --dry-run
    py scripts/apply_visual_update.py
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Filename/asset IDs supplied by the server owner. The unsigned CDN form
# avoids retaining expiring media proxy signatures in the publication JSON.
DIVIDER_URL = 'https://cdn.discordapp.com/attachments/1196381500342550629/1575192653509693553/RH_Divider.png'
ART = {
    'moderation-tiers': ('image_08', 'image_09'),
    'partnerships-advertising': ('image_05', 'image_07'),
    'community-policies': ('image_10', 'image_11'),
    'terms-privacy-data-use': ('image_10', 'image_11'),
    'union-member-rights': ('image_12', 'image_13'),
    'getting-most-rosehaven': ('image_03', 'image_04'),
    'moderators-administrators': ('image_10', 'image_11'),
    'ambassadors-manual': ('image_05', 'image_07'),
    'community-team-manual': ('image_14', 'image_15'),
    'union-representative-manual': ('image_12', 'image_13'),
    'staff-overview': ('image_10', 'image_11'),
    'full-staff-index': ('image_03', 'image_04'),
    # The commissions subsection is policy documentation; use policy artwork.
    'commissions-forum-rules': ('image_10', 'image_11'),
}


def update_document(document: dict) -> dict:
    doc = json.loads(json.dumps(document, ensure_ascii=False))
    assets = doc['assets']
    assets['image_06'] = DIVIDER_URL
    for rid, pair in ART.items():
        for name in pair:
            if name not in assets:
                raise ValueError(f'Cannot update {rid}: asset {name} is missing')
    for resource in doc['resources']:
        rid = resource['id']
        blocks = resource['blocks']
        header_asset, footer_asset = ART.get(rid, (None, None))
        if header_asset:
            image = next((b for b in blocks if b['type']=='image'), None)
            if image is None:
                blocks.insert(1, {'type':'image', 'id':'header-art', 'asset':header_asset})
            else:
                image['asset'] = header_asset
        new_blocks = []
        for block in blocks:
            if block['type'] == 'divider':
                continue
            if block['type'] in ('title', 'heading'):
                # Decorative code formatting prevented Markdown hyperlinks
                # in headings from rendering as actual clickable links.
                block['text'] = block['text'].replace('`', '')
            if block['type']=='heading' and re.match(r'^\s*##(?!#)\s', block.get('text','')):
                new_blocks.append({'type':'divider',
                                   'id':'divider-before-' + block['id'],
                                   'asset':'image_06'})
            new_blocks.append(block)
        resource['blocks'] = new_blocks
        if isinstance(resource.get('index_title'),str):
            resource['index_title'] = resource['index_title'].replace('`','')
        footer = resource.get('footer', [])
        if footer_asset:
            image = next((b for b in footer if b['type']=='image'), None)
            if image is None:
                footer.append({'type':'image', 'id':'footer-art','asset':footer_asset})
            else:
                image['asset'] = footer_asset
        # Keep credits/navigation above the supplied bottom artwork.
        resource['footer'] = [b for b in footer if b['type'] != 'image'] + \
                             [b for b in footer if b['type'] == 'image']
    if isinstance(doc.get('master_index'),dict):
        doc['master_index']['title'] = doc['master_index']['title'].replace('`','')
    return doc


def validate(doc: dict):
    from rosehaven_core import compile_plan
    plan = compile_plan(doc, verify_links=False)
    if plan.issues:
        raise ValueError('Updated publication is invalid: ' + '; '.join(plan.issues[:8]))
    return plan


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    path = ROOT / 'publication' / 'rosehaven_publication_full_from_live_policies.json'
    if not path.exists():
        raise SystemExit(f'Publication JSON not found: {path}')
    original = json.loads(path.read_text(encoding='utf-8-sig'))
    updated = update_document(original)
    plan = validate(updated)
    print(f'Documents: {len(updated["resources"])}; planned messages: {plan.message_count}; '
          f'compile warnings: {len(plan.warnings)}; errors: {len(plan.issues)}')
    print('Preserved existing destinations, including custom forum tag IDs.')
    if updated == original:
        print('Already updated; no changes written.')
        return 0
    if args.dry_run:
        print('DRY RUN: would update publication content/assets after creating a backup.')
        return 0
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = path.with_name(path.stem + f'.before-visual-update-{stamp}-{uuid4().hex[:6]}.json')
    shutil.copy2(path, backup)
    temporary = path.with_name('.' + path.name + '.' + uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(updated,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    os.replace(temporary, path)
    print(f'Backup: {backup}')
    print(f'Updated: {path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
