#!/usr/bin/env python3
"""Merge the former Commissions publication into the ISO & Offering resource.

Offline JSON-only transformation. Preserves local forum tag IDs and every other
publication destination. Does not edit live Discord/YAGPDB or saved publication state.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

DEFAULT_FILE = Path('publication/rosehaven_publication_full_from_live_policies.json')
DATA_FILE = Path(__file__).with_name('commission_section_source.json')
BLOCK_IDS = ('divider-before-commission-guidance', 'commission-guidance', 'body-commission-guidance-01')


def entry(resource, block_id, section='blocks'):
    return next((b for b in resource.get(section, []) if b.get('id') == block_id), None)


def get_resource(doc, rid):
    return next((r for r in doc['resources'] if r.get('id') == rid), None)


def replace_variant(text, old, new):
    if new in text:
        return text
    if old not in text:
        raise ValueError(f'Unexpected source wording, unable to patch: {old[:90]}')
    return text.replace(old, new, 1)


def merge(doc, commission_text):
    """Patch one source manifest in memory. Safe to call repeatedly."""
    if doc.get('schema_version') != 1 or not isinstance(doc.get('resources'), list) or not isinstance(doc.get('destinations'), dict):
        raise ValueError('Not a Rosehaven schema_version 1 publication JSON')
    iso = get_resource(doc, 'iso-offering')
    community = get_resource(doc, 'community-policies')
    if not iso or iso.get('destination') != 'iso_offering' or not community:
        raise ValueError('Required ISO & Offering or Community Policies resource missing')
    retained_body = entry(community, 'body-paid-work-and-commissions-01')
    if not retained_body:
        raise ValueError('Community Policies commission text missing')

    old = get_resource(doc, 'commissions-forum-rules')
    if old:
        if old.get('destination') != 'commissions':
            raise ValueError('Unexpected Commissions resource destination')
        old_body = entry(old, 'body-paid-work-and-commissions-01')
        if not old_body or old_body.get('text') != retained_body.get('text'):
            raise ValueError('Standalone Commissions rules differ from retained policy: refusing data loss')
    if any(r.get('destination') == 'commissions' and r is not old for r in doc['resources']):
        raise ValueError('Unexpected extra resource in the old Commissions destination')
    if old:
        doc['resources'] = [r for r in doc['resources'] if r is not old]
    doc['destinations'].pop('commissions', None)
    doc['manual_links'] = [k for k in doc.get('manual_links', []) if k != 'yagpdb_commissions_post']

    # Carry the exact original standalone policy into ISO, adapted only to
    # avoid a redundant self-link for the forum where the text now appears.
    normalized = commission_text.replace(
        'Post commission advertisements in [ISO & Offering]({{url:iso-offering}}) and follow its rules',
        'Post commission advertisements here in **ISO & Offering** and follow this forum\'s rules',
    )
    if normalized == commission_text:
        raise ValueError('Could not adapt the original Commissions self-link')

    # Ensure the prior no-commissions patch's topical changes are present,
    # including on older versions that still contain the redundant forum.
    intro = entry(iso, 'body-intro-01')
    intro['text'] = replace_variant(
        intro['text'],
        'Use this forum for roleplay-related requests and offers, creative commissions, contributor recruitment, collaborations, and resources.',
        'Use this forum for roleplay-related searches, requests and offers, creative commissions, contributor recruitment, collaborations, and resources.',
    )
    uses = entry(iso, 'body-valid-uses-01')
    if '- art, writing, editing, and other creative commissions' not in uses['text']:
        uses['text'] = replace_variant(
            uses['text'],
            '- paid creative or administrative services where permitted',
            '- art, writing, editing, and other creative commissions\n- paid creative or administrative services where permitted',
        )

    found = [entry(iso, id) for id in BLOCK_IDS]
    if all(found):
        if found[2].get('text') != normalized:
            raise ValueError('ISO already contains different commission guidance; refusing to overwrite')
    elif any(found):
        raise ValueError('ISO has only part of the commission guidance blocks; refusing to duplicate')
    else:
        paid_end = next((i for i, b in enumerate(iso['blocks']) if b.get('id') == 'body-paid-offers-01'), None)
        if paid_end is None:
            raise ValueError('Could not locate insertion point after ISO Paid Offers')
        sample_divider = entry(iso, 'divider-before-paid-offers')
        if not sample_divider or not sample_divider.get('asset'):
            raise ValueError('ISO divider asset missing')
        iso['blocks'][paid_end+1:paid_end+1] = [
            {'type': 'divider', 'id': BLOCK_IDS[0], 'asset': sample_divider['asset']},
            {'type': 'heading', 'id': BLOCK_IDS[1],
             'text': '## > :rhredrose: ***__COMMISSION RULES__***',
             'index_label': 'COMMISSION RULES'},
            {'type': 'body', 'id': BLOCK_IDS[2], 'text': normalized},
        ]

    link = entry(iso, 'yagpdb-message-link')
    if not link or '{{manual:yagpdb_iso_offering_post}}' not in link.get('text', ''):
        raise ValueError('ISO YAGPDB binding is missing or unexpected')
    link['text'] = '[YAGPDB information for ISO, offers and commissions]({{manual:yagpdb_iso_offering_post}})'
    checkpoint = entry(iso, 'yagpdb-checkpoint')
    if not checkpoint or checkpoint.get('binds') != ['yagpdb_iso_offering_post']:
        raise ValueError('ISO YAGPDB checkpoint unexpectedly changed')
    checkpoint['message'] = (
        'Confirm that the YAGPDB information post for ISO & Offering also covers commissions. '
        'Copy that ISO forum-post message URL, then use /publish_bind with key '
        'yagpdb_iso_offering_post and this job ID, followed by /publish_resume. '
        'Do NOT run the obsolete Commissions-forum checkpoint or link its old post.'
    )
    nav = entry(iso, 'navigation-01', section='footer')
    policy_url = '[Paid Work and Commissions policy]({{url:community-policies.paid-work-and-commissions}})'
    if policy_url not in nav['text']:
        nav['text'] += '\n:rhredrose: ' + policy_url

    partnerships = get_resource(doc, 'partnerships-advertising')
    mm = entry(partnerships, 'body-partner-matchmaker-01')
    mm['text'] = replace_variant(mm['text'],
        'Personal RP, ISO & Offering, and commission advertisements are excluded.',
        'Personal RP and ISO & Offering posts (including commission listings) are excluded.')
    mm['text'] = replace_variant(mm['text'],
        'Use the designated forums for personal RP searches, TTRPG recruitment, staff searches, commissions, and general ISO posts.',
        'Use the personal RP forums for partner searches and ISO & Offering for TTRPG recruitment, staff searches, commissions, and general requests.')

    guide = get_resource(doc, 'getting-most-rosehaven')
    if guide:
        body = entry(guide, 'body-advertising-partnerships-and-matchmaking-01')
        body['text'] = replace_variant(body['text'],
            'For personal RP partners, TTRPG campaigns, commissions, and other requests, use the relevant forums.',
            'For personal RP partners, use the personal RP forums. For TTRPG campaigns, commissions, and other requests, use ISO & Offering.')

    src = doc.get('source')
    if isinstance(src, dict):
        label = src.get('missing_standalone_tabs_from_older_deployment_guide')
        if isinstance(label, list):
            src['missing_standalone_tabs_from_older_deployment_guide'] = [
                'Commissions (rules and YAGPDB information merged into ISO & Offering; full policy retained in Community Policies)'
                if isinstance(x, str) and x.startswith('Commissions (') else x
                for x in label
            ]
    for res in doc['resources']:
        serialized = json.dumps(res, ensure_ascii=False)
        if ('{{url:commissions' in serialized or '{{manual:yagpdb_commissions_post}}' in serialized):
            raise ValueError('Obsolete Commissions link remains in ' + str(res.get('id')))
    if len(set(doc['manual_links'])) != len(doc['manual_links']):
        raise ValueError('Duplicate manual link keys')
    return doc


def validate(doc):
    # This is a local runtime import of the publisher's offline compiler. The
    # script is still useful if the live publisher is not importable.
    try:
        from rosehaven_core import compile_plan
    except ImportError as exc:
        raise ValueError("rosehaven_core.py was not found; install the publisher before running the updater") from exc
    plan = compile_plan(doc)
    if plan.issues or plan.warnings:
        raise ValueError(f'Publisher compilation failed: issues={plan.issues}, warnings={plan.warnings}')
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', type=Path, default=DEFAULT_FILE, help='Local publication JSON path')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    file = args.file.resolve()
    original = file.read_bytes()
    d = json.loads(original.decode('utf-8-sig'))
    payload = json.loads(DATA_FILE.read_text(encoding='utf-8'))
    merge(d, payload['commission_rules_body'])
    # When installed under <bot>/scripts, import the compiler from <bot>.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    plan = validate(d)
    iso = get_resource(d, 'iso-offering')
    print('Resources:', len(d['resources']))
    print('Destinations:', len(d['destinations']))
    print('ISO commission section:', [b['id'] for b in iso['blocks'] if b.get('id') in BLOCK_IDS])
    print('ISO YAGPDB checkpoint:', entry(iso, 'yagpdb-checkpoint')['binds'])
    print('Obsolete YAGPDB commission key:', 'yagpdb_commissions_post' in d['manual_links'])
    if plan:
        print('Publisher messages:', plan.message_count)
        print('YAGPDB checkpoints:', sum(s.kind == 'pause' for s in plan.steps))
    if args.dry_run:
        print('DRY RUN - no files changed.')
        return
    new = (json.dumps(d, ensure_ascii=False, indent=2)+'\n').encode('utf-8')
    if original == new:
        print('Already up to date - no changes.')
        return
    backup = file.with_name(f'{file.stem}.before-iso-merge-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json')
    backup.write_bytes(original)
    temp = file.with_suffix('.json.tmp')
    temp.write_bytes(new)
    temp.replace(file)
    print('Backup:', backup)
    print('Updated:', file)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, FileNotFoundError, KeyError, json.JSONDecodeError, OSError) as e:
        sys.exit(f'No changes applied: {e}')
