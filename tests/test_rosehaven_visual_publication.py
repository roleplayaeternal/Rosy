"""Regression tests for heading art, custom emoji lookup, and safe publication repairs."""
from __future__ import annotations
import copy
import importlib
import json
import re
import sys
import types
from pathlib import Path

import pytest

from rosehaven_core import (
    CUSTOM_EMOJI, PublicationError, compile_plan, custom_emoji_names,
    render_custom_emojis, select_plan,
)
from scripts.apply_visual_update import ART, DIVIDER_URL
from scripts.fix_visual_layout import transform, TIER_IMAGE
from scripts.rebuild_single_document import proposed_changes

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'publication' / 'rosehaven_publication_full_from_live_policies.json'


def read():
    return json.loads(SOURCE.read_text(encoding='utf-8'))


def test_manifest_is_updated_idempotently():
    doc = read()
    amended, stats = transform(doc)
    assert amended == doc
    assert not stats['changed_resources']
    assert amended['assets']['image_08'] == TIER_IMAGE
    assert amended['assets']['image_06'] == DIVIDER_URL
    plan=compile_plan(amended)
    assert not plan.issues and not plan.warnings
    assert plan.message_count == 728


def test_dividers_are_only_before_later_h2_sections():
    doc = read()
    total = 0
    for resource in doc['resources']:
        blocks = resource['blocks']
        assert blocks[0]['type'] == 'image'
        assert blocks[1]['type'] == 'title'
        for i, block in enumerate(blocks):
            if block['type'] == 'heading' and re.match(r'^\s*##(?!#)\s',block['text']):
                total += 1
                if not any(b['type']=='heading' and b['text'].startswith('## ') for b in blocks[:i]):
                    assert i == 0 or blocks[i-1]['type'] != 'divider'
                else:
                    previous = blocks[i-1]
                    assert previous['type'] == 'divider'
                    assert previous['asset'] == 'image_06'
                    assert previous['id'] == 'divider-before-' + block['id']
    assert total == 130


def test_art_pairs_and_title_link_markup():
    doc = read()
    for resource in doc['resources']:
        rid = resource['id']
        if rid in ART:
            header,footer = ART[rid]
            assert resource['blocks'][0]['type'] == 'image'
            assert resource['blocks'][0]['asset'] == header, rid
            assert resource['footer'][-1]['type'] == 'image'
            assert resource['footer'][-1]['asset'] == footer, rid
        for block in resource['blocks']:
            if block['type'] in ('title','heading'):
                assert '`' not in block['text'], (rid,block['id'])
                assert '](<https' not in block['text'], (rid,block['id'])
    title=doc['resources'][0]['blocks'][1]['text']
    assert '[𝙎𝙚𝙫𝙚𝙧𝙞𝙩𝙮 & 𝙈𝙚𝙧𝙘𝙮](https://' in title


def test_default_tag_ids_are_preserved_on_update():
    doc=read()
    modified=copy.deepcopy(doc)
    modified['destinations']['all_ages_servers']['create_thread']['tag_ids']=['123456789']
    intro=next(b for b in modified['resources'][0]['blocks'] if b['id']=='body-intro-01')
    intro['text']+='\nCustom policy note.'
    result,_=transform(modified)
    assert result['destinations'] == modified['destinations']
    assert 'Custom policy note' in next(b for b in result['resources'][0]['blocks'] if b['id']=='body-intro-01')['text']


def test_scoped_moderation_phase_all_has_body_index_and_footer():
    doc=read()
    full=compile_plan(doc,verify_links=False)
    chosen=select_plan(doc,full,channel='policies_moderation_tiers',phase='all')
    assert not chosen.issues
    assert chosen.message_count==28
    assert [s.stage for s in chosen.steps].count('substantive')==26
    assert [s.stage for s in chosen.steps].count('indexes')==1
    assert [s.stage for s in chosen.steps].count('footers')==1
    assert chosen.steps[-1].key=='moderation-tiers.footer.art-01.0'


def test_custom_rose_shortcodes_resolve_only_with_known_guild_markup():
    given='## :rhblackrose: **[Severity & Mercy](<https://example.com/image>)** :rhblackrose:'
    assert custom_emoji_names(given)=={'rhblackrose'}
    with pytest.raises(PublicationError,match='Custom emoji'):
        render_custom_emojis(given,{})
    final=render_custom_emojis(given,{'rhblackrose':'<:rhblackrose:123456789012345678>'})
    assert final.count('<:rhblackrose:123456789012345678>')==2
    assert not CUSTOM_EMOJI.search(final)
    assert '[Severity & Mercy](<https://example.com/image>)' in final


def test_registry_rebuild_only_removes_selected_resource():
    sample={
        'messages': {
            'moderation-tiers.title.0': {'resource':'moderation-tiers'},
            'moderation-tiers.body.0': {'resource':'moderation-tiers'},
        },
        'anchors': {
            'moderation-tiers': {'message_key':'moderation-tiers.title.0'},
            'moderation-tiers.title': {'message_key':'moderation-tiers.title.0'},
            'stray': {'message_key':'not-a-target'},
        },
        'destinations': {
            'policies_moderation_tiers': {'forum_id':'5','thread_id':'7'},
            'policies_community_policies': {'forum_id':'5','thread_id':'8'},
        }
    }
    messages, anchors, dest = proposed_changes(sample,'moderation-tiers','policies_moderation_tiers')
    assert set(messages)==set(sample['messages'])
    assert set(anchors)=={'moderation-tiers','moderation-tiers.title'}
    assert dest==['policies_moderation_tiers']


@pytest.mark.asyncio
async def test_guild_emoji_map_uses_animated_and_static(monkeypatch):
    # Mock discord module, avoiding live Discord API or credentials in tests.
    discord=types.ModuleType('discord')
    appcommands=types.ModuleType('discord.app_commands')
    discord.app_commands=appcommands
    discord.HTTPException=type('HTTPException',(Exception,),{})
    monkeypatch.setitem(sys.modules,'discord',discord)
    monkeypatch.setitem(sys.modules,'discord.app_commands',appcommands)
    sys.modules.pop('rosehaven_extension',None)
    try:
        ext=importlib.import_module('rosehaven_extension')
        service=ext.PublicationService.__new__(ext.PublicationService)
        service.guild_id=77
        guild=types.SimpleNamespace(emojis=[
            types.SimpleNamespace(name='rhblackrose',id=123456789012345678,animated=False),
            types.SimpleNamespace(name='rhgoldenrose',id=234567890123456789,animated=True),
        ])
        service.client=types.SimpleNamespace(get_guild=lambda gid:guild)
        from rosehaven_core import Plan,Step
        plan=Plan(steps=[Step(kind='send',key='x',stage='substantive',
                              content=':rhblackrose: and :rhgoldenrose:')])
        markup,issues=await service.resolve_custom_emojis(plan)
        assert not issues
        assert markup=={'rhblackrose':'<:rhblackrose:123456789012345678>',
                        'rhgoldenrose':'<a:rhgoldenrose:234567890123456789>'}
    finally:
        sys.modules.pop('rosehaven_extension',None)


@pytest.mark.asyncio
async def test_missing_rose_emoji_blocks_publication(monkeypatch):
    discord=types.ModuleType('discord')
    appcommands=types.ModuleType('discord.app_commands')
    discord.app_commands=appcommands
    discord.HTTPException=type('HTTPException',(Exception,),{})
    monkeypatch.setitem(sys.modules,'discord',discord)
    monkeypatch.setitem(sys.modules,'discord.app_commands',appcommands)
    sys.modules.pop('rosehaven_extension',None)
    try:
        ext=importlib.import_module('rosehaven_extension')
        service=ext.PublicationService.__new__(ext.PublicationService)
        service.guild_id=77
        guild=types.SimpleNamespace(emojis=[],fetch_emojis=lambda:empty_coroutine())
        service.client=types.SimpleNamespace(get_guild=lambda gid:guild)
        from rosehaven_core import Plan,Step
        plan=Plan(steps=[Step(kind='send',key='x',stage='substantive',content=':rhredrose:')])
        markup,issues=await service.resolve_custom_emojis(plan)
        assert not markup
        assert 'rhredrose' in issues[0]
    finally:
        sys.modules.pop('rosehaven_extension',None)


async def empty_coroutine():
    return []
