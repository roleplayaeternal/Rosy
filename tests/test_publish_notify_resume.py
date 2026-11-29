"""Offline verification of persistent notification/resume and JSON layout repair."""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types

import pytest

from rosehaven_core import PublicationError, Step, compile_plan
from scripts.fix_visual_layout import ANGLE_LINK, TIER_IMAGE, transform


@pytest.fixture
def extension(monkeypatch, tmp_path):
    discord = types.ModuleType('discord')
    appcommands = types.ModuleType('discord.app_commands')
    discord.app_commands = appcommands
    discord.HTTPException = type('HTTPException', (Exception,), {})

    class AllowedMentions:
        def __init__(self, **kw): self.keywords = kw
        @classmethod
        def none(cls): return cls(users=False, roles=False, everyone=False)

    discord.AllowedMentions = AllowedMentions
    monkeypatch.setitem(sys.modules, 'discord', discord)
    monkeypatch.setitem(sys.modules, 'discord.app_commands', appcommands)
    sys.modules.pop('rosehaven_extension', None)
    ext = importlib.import_module('rosehaven_extension')
    monkeypatch.setattr(ext, 'JOBS', tmp_path / 'jobs')
    monkeypatch.setattr(ext, 'REGISTRY_PATH', tmp_path / 'published-links.json')
    ext.JOBS.mkdir()
    yield ext
    sys.modules.pop('rosehaven_extension', None)


def create_service(ext, tmp_path, client=None):
    obj = ext.PublicationService.__new__(ext.PublicationService)
    obj.guild_id = 716097476754407476
    obj.client = client or types.SimpleNamespace(get_channel=lambda _: None)
    obj.registry = {'messages':{}, 'anchors':{}, 'destinations':{}, 'manual_links':{}}
    obj.lock = asyncio.Lock()
    obj.task = None
    obj.active_job_id = None
    obj.pause_flag = False
    return obj


def save_test_job(ext, service, job_id, owner, status='paused', updated='2026-11-25T00:00:00+00:00'):
    job = {'job_id': job_id, 'guild_id': str(service.guild_id),
           'notify_user_id': str(owner), 'status': status,
           'updated_utc': updated, 'created_utc': updated, 'step_count': 2,
           'cursor': 1, 'required_bindings':[]}
    service.save_job(job)
    ext.write_json(service.manifest_path(job_id), {'schema_version': 1})
    return job


def test_default_job_after_restart(extension, tmp_path):
    service = create_service(extension, tmp_path)
    job_id = '0123456789abcdef'
    save_test_job(extension, service, job_id, 777)
    restarted = create_service(extension, tmp_path)
    assert restarted.find_job('', 777, allowed_statuses={'paused'})['job_id'] == job_id
    with pytest.raises(PublicationError, match='No matching'):
        restarted.find_job('', 888, allowed_statuses={'paused'})


def test_never_silently_bind_or_resume_wrong_job(extension, tmp_path):
    svc = create_service(extension, tmp_path)
    save_test_job(extension, svc, '0123456789abcdef', 777)
    save_test_job(extension, svc, 'fedcba9876543210', 777)
    with pytest.raises(PublicationError, match='Multiple unfinished'):
        svc.find_job('', 777, allowed_statuses={'paused'})
    assert svc.find_job('fedcba9876543210', 777)['job_id'] == 'fedcba9876543210'
    assert svc.find_job('', 777, latest_if_many=True)['job_id'] in ('fedcba9876543210', '0123456789abcdef')


def test_notify_message_includes_ping_cursor_and_binding(extension):
    job = {'job_id':'0123456789abcdef', 'notify_user_id':'777',
           'cursor':15,'step_count':750,
           'pause_reason':'Run YAGPDB in ISO and bind the resulting message URL.',
           'required_bindings':['yagpdb_iso_offering_post']}
    step=Step(kind='pause',stage='substantive',key='iso-offering.yagpdb-checkpoint',
              destination='iso_offering',resource='iso-offering')
    text=extension.notification_message(job,'checkpoint',step,last_link='https://discord.com/channels/1/2/3')
    assert text.startswith('<@777>')
    assert '15/750' in text
    assert 'iso-offering.yagpdb-checkpoint' in text
    assert 'yagpdb_iso_offering_post' in text
    assert '/publish_resume' in text
    assert 'https://discord.com/channels/1/2/3' in text
    assert len(text) <= 1900


@pytest.mark.asyncio
async def test_notifier_mentions_in_original_channel(extension, tmp_path):
    messages = []
    class FakeChannel:
        async def send(self, message, allowed_mentions):
            messages.append((message, allowed_mentions))
    client = types.SimpleNamespace(get_channel=lambda cid: FakeChannel(),
                                   fetch_channel=None)
    service=create_service(extension,tmp_path,client)
    job={'job_id':'0123456789abcdef','notify_user_id':'777','notify_channel_id':'999',
         'cursor':3,'step_count':5,'pause_reason':'Manual checkpoint',
         'required_bindings':['yagpdb_iso_offering_post']}
    await service.notify_stop(job,'checkpoint',Step(kind='pause',key='iso-offering.cp',
                              stage='substantive',resource='iso-offering',destination='iso_offering'))
    assert len(messages)==1
    assert messages[0][0].startswith('<@777>')
    assert messages[0][1].keywords['users'] is True
    assert messages[0][1].keywords['everyone'] is False


@pytest.mark.asyncio
async def test_notifier_dm_fallback(extension, tmp_path):
    messages=[]
    class BadChannel:
        async def send(self, *args, **kwargs):
            raise extension.discord.HTTPException('No send permission')
    class FakeUser:
        async def send(self, message, allowed_mentions):
            messages.append(message)
    client=types.SimpleNamespace(get_channel=lambda cid:BadChannel(),
                                 get_user=lambda uid:FakeUser())
    service=create_service(extension,tmp_path,client)
    job={'job_id':'0123456789abcdef','notify_user_id':'777','notify_channel_id':'999',
         'cursor':3,'step_count':5,'pause_reason':'Manual checkpoint',
         'required_bindings':[]}
    await service.notify_stop(job,'paused')
    assert len(messages)==1 and 'Publication paused' in messages[0]


def test_errors_are_safe_for_discord_messages(extension):
    msg=extension.short_error(PublicationError('Very long validation error ' * 200))
    assert len(msg)<=1550
    assert msg.endswith('...')


def test_visual_json_rewrite_keeps_rules_and_fixes_layout():
    path = __import__('pathlib').Path(__file__).resolve().parents[1] / 'publication' / 'rosehaven_publication_full_from_live_policies.json'
    doc=json.loads(path.read_text(encoding='utf-8'))
    prior_destinations=json.dumps(doc['destinations'],sort_keys=True)
    modified,stats=transform(doc)
    assert modified['assets']['image_08']==TIER_IMAGE
    assert json.dumps(modified['destinations'],sort_keys=True)==prior_destinations
    assert stats['headers_moved']==0
    assert stats['first_dividers_removed']==0
    for r in modified['resources']:
        assert r['blocks'][0]['type']=='image'
        assert r['blocks'][1]['type']=='title'
        first_heading=next(b for b in r['blocks'] if b['type']=='heading' and b['text'].startswith('## '))
        assert not any(b['id']=='divider-before-'+first_heading['id'] for b in r['blocks'])
    intro=modified['resources'][0]['blocks'][2]['text']
    assert '\n- age\n- mental health\n- mental state' in intro
    assert '\n- planning or premeditation\n- persistence' in intro
    assert not ANGLE_LINK.search(modified['resources'][0]['blocks'][1]['text'])
    plan=compile_plan(modified)
    assert not plan.issues and not plan.warnings
    assert plan.message_count==728
    assert any(s.key.startswith('moderation-tiers.index') for s in plan.steps)
    assert any(s.key.startswith('moderation-tiers.footer') for s in plan.steps)
    transformed_again, stats_again=transform(modified)
    assert stats_again['headers_moved']==0
    assert stats_again['first_dividers_removed']==0
    assert stats_again['angle_links_fixed']==0
    assert not compile_plan(transformed_again).issues

@pytest.mark.asyncio
async def test_run_job_notifies_immediately_at_yagpdb_checkpoint(extension, tmp_path):
    svc=create_service(extension,tmp_path)
    job_id='0123456789abcdef'
    job=save_test_job(extension,svc,job_id,777,status='ready')
    job.update({'cursor':1,'pending':None,'pause_reason':None,'required_bindings':[],
                'manual_links':{},'step_count':3,'success_count':1,'edit_count':0,'unchanged_count':0})
    svc.save_job(job)
    plan=types.SimpleNamespace(steps=[
        Step(kind='send',key='iso-offering.title.0',stage='substantive',resource='iso-offering',destination='iso_offering'),
        Step(kind='pause',key='iso-offering.yagpdb-checkpoint',stage='substantive',
             resource='iso-offering',destination='iso_offering',notice='Run YAGPDB ISO setup',
             bindings=['yagpdb_iso_offering_post']),
        Step(kind='send',key='iso-offering.after.0',stage='substantive',resource='iso-offering',destination='iso_offering')])
    svc.validate_job_document=lambda saved: ({'settings':{'message_delay_seconds':0.5}},plan)
    async def recovered(*args): return True
    svc._recover_pending=recovered
    notified=[]
    async def fake_notifier(job,kind,step=None): notified.append((kind,step.key if step else None,job['cursor']))
    svc.notify_stop=fake_notifier
    await svc.run_job(job_id)
    stored=svc.load_job(job_id)
    assert stored['status']=='paused' and stored['cursor']==2
    assert stored['required_bindings']==['yagpdb_iso_offering_post']
    assert notified==[('checkpoint','iso-offering.yagpdb-checkpoint',2)]


@pytest.mark.asyncio
async def test_run_job_error_notifies_precise_step(extension, tmp_path):
    svc=create_service(extension,tmp_path)
    job_id='0123456789abcdef'
    job=save_test_job(extension,svc,job_id,777,status='ready')
    job.update({'cursor':1,'pending':None,'required_bindings':[], 'manual_links':{},
                'step_count':2,'success_count':0,'edit_count':0,'unchanged_count':0})
    svc.save_job(job)
    plan=types.SimpleNamespace(steps=[
        Step(kind='send',key='other.title.0',stage='substantive',resource='other',destination='dest'),
        Step(kind='send',key='other.bad.0',stage='substantive',resource='other',destination='dest')])
    svc.validate_job_document=lambda saved: ({'settings':{'message_delay_seconds':0.5}},plan)
    async def recovered(*args): return True
    svc._recover_pending=recovered
    async def fail(*args): raise PublicationError('Discord permission revoked')
    svc.perform_step=fail
    notified=[]
    async def notifier(job,kind,step=None): notified.append((kind,step.key if step else None))
    svc.notify_stop=notifier
    await svc.run_job(job_id)
    stored=svc.load_job(job_id)
    assert stored['status']=='error'
    assert 'permission revoked' in stored['error']
    assert notified==[('error','other.bad.0')]
