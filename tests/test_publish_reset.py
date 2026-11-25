"""Offline tests for the administrator publication-state reset."""
import asyncio
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

# Stub Discord (not needed for testing the local registry implementation).
if 'discord' not in sys.modules:
    discord = types.ModuleType('discord')
    app_commands = types.ModuleType('discord.app_commands')
    discord.app_commands = app_commands
    sys.modules['discord'] = discord
    sys.modules['discord.app_commands'] = app_commands

ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR))
import rosehaven_extension as extension


@pytest.fixture
def service(tmp_path, monkeypatch):
    root = tmp_path / 'publication_state'
    jobs = root / 'jobs'
    jobs.mkdir(parents=True)
    registry = root / 'published-links.json'
    monkeypatch.setattr(extension, 'ROOT', root)
    monkeypatch.setattr(extension, 'JOBS', jobs)
    monkeypatch.setattr(extension, 'REGISTRY_PATH', registry)
    srv = extension.PublicationService(client=object(), guild_id=123456789)
    return srv


def seed_data(srv):
    srv.registry['messages']['a'] = {'message_id': '1'}
    srv.registry['anchors']['x'] = 'https://discord.com/channels/123/456/789'
    srv.registry['manual_links']['yagpdb_a'] = 'https://discord.com/channels/123/456/789'
    srv.persist_registry()
    extension.write_json(extension.JOBS / 'abcdef0123456789.json', {
        'job_id': 'abcdef0123456789', 'guild_id': str(srv.guild_id),
        'status': 'paused', 'cursor': 3,
    })
    extension.write_json(extension.JOBS / 'abcdef0123456789.manifest.json', {'guild_id': str(srv.guild_id)})
    extension.write_json(extension.ROOT / 'executed-channel-operations.json', {'op-1': 'done'})
    (extension.ROOT / 'preview-example.txt').write_text('historical preview', encoding='utf8')


def test_reset_preserves_backup_and_channel_history(service):
    seed_data(service)
    result = asyncio.run(service.reset_publication_state())
    backup = Path(result['backup'])
    assert result['jobs'] == 1
    assert result['messages'] == 1
    assert result['anchors'] == 1
    assert backup.is_dir()
    assert (backup / 'jobs' / 'abcdef0123456789.json').exists()
    assert (backup / 'jobs' / 'abcdef0123456789.manifest.json').exists()
    assert json.loads((backup / 'published-links.json').read_text())['messages'] == {'a': {'message_id': '1'}}
    assert service.registry['messages'] == {}
    assert service.registry['anchors'] == {}
    assert service.registry['manual_links'] == {}
    assert list(extension.JOBS.iterdir()) == []
    assert json.loads((extension.ROOT / 'executed-channel-operations.json').read_text()) == {'op-1': 'done'}
    assert (extension.ROOT / 'preview-example.txt').read_text() == 'historical preview'


def test_second_reset_creates_distinct_backup(service):
    seed_data(service)
    first = asyncio.run(service.reset_publication_state())
    second = asyncio.run(service.reset_publication_state())
    assert first['backup'] != second['backup']
    assert Path(first['backup']).exists()
    assert Path(second['backup']).exists()
    assert second['messages'] == 0 and second['jobs'] == 0


def test_refuses_active_job_without_mutation(service):
    seed_data(service)

    async def run():
        work = asyncio.create_task(asyncio.sleep(60))
        service.task = work
        try:
            with pytest.raises(extension.PublicationError, match='running'):
                await service.reset_publication_state()
        finally:
            work.cancel()
            try:
                await work
            except asyncio.CancelledError:
                pass
            service.task = None

    asyncio.run(run())
    assert service.registry['messages']
    assert extension.REGISTRY_PATH.exists()
    assert (extension.JOBS / 'abcdef0123456789.json').exists()
    assert list((extension.ROOT / 'backups').glob('*')) == [] if (extension.ROOT / 'backups').exists() else True


def test_refuses_when_channel_operations_running(service):
    seed_data(service)

    async def run():
        async with service.channels_lock:
            with pytest.raises(extension.PublicationError, match='operations'):
                await service.reset_publication_state()

    asyncio.run(run())
    assert service.registry['messages']
    assert extension.REGISTRY_PATH.exists()


def test_resetting_flag_blocks_new_jobs(service):
    service.resetting = True
    with pytest.raises(extension.PublicationError, match='state reset'):
        service.start_job('abcdef0123456789')
    with pytest.raises(extension.PublicationError, match='state reset'):
        service.make_job({}, types.SimpleNamespace(steps=[], message_count=0))
    service.resetting = False


def test_registry_restored_when_jobs_move_fails(service, monkeypatch):
    seed_data(service)
    original_replace = Path.replace
    def broken_replace(self, target):
        if self == extension.JOBS and str(target).endswith('jobs'):
            raise OSError('simulated access denied')
        return original_replace(self, target)
    monkeypatch.setattr(Path, 'replace', broken_replace)
    with pytest.raises(extension.PublicationError, match='original publication records restored'):
        asyncio.run(service.reset_publication_state())
    assert extension.REGISTRY_PATH.exists()
    assert (extension.JOBS / 'abcdef0123456789.json').exists()
    assert service.registry['messages']


def test_slash_command_is_registered():
    # Registration is lazy; plain identity decorators suffice to test the command.
    class FakeAppCommands:
        def __init__(self):
            self.commands={}
        def guild_only(self):
            return lambda func: func
        def default_permissions(self, **kw):
            return lambda func: func
        def describe(self, **kw):
            return lambda func: func
    app = FakeAppCommands()
    prev = extension.app_commands
    extension.app_commands = app
    class FakeTree:
        def command(self, name, **kwargs):
            return lambda func: (app.commands.update({name: func}) or func)
    class FakeDiscord:
        Object = lambda *args, **kwargs: object()
    prev_discord = extension.discord
    extension.discord = FakeDiscord
    try:
        client = types.SimpleNamespace(tree=FakeTree())
        extension.register_rosehaven(client, 123456789)
        assert 'publish_reset' in app.commands
        assert 'publish_resume' in app.commands
        import inspect
        sig=inspect.signature(app.commands['publish_reset'])
        assert 'confirm' in sig.parameters
    finally:
        extension.app_commands = prev
        extension.discord = prev_discord


def test_confirm_command_requires_admin_phrase_and_executes_reset(service):
    seed_data(service)
    commands={}
    class FakeAppCommands:
        def guild_only(self): return lambda f: f
        def default_permissions(self, **kw): return lambda f: f
        def describe(self, **kw): return lambda f: f
    class FakeTree:
        def command(self, name, **kw):
            def register(f):
                commands[name]=f
                return f
            return register
    class FakeGuild: pass
    class FakeMember:
        guild_permissions = types.SimpleNamespace(administrator=True)
    class FakeDiscord:
        Object = lambda *a, **kw: object()
        Guild = FakeGuild
        Member = FakeMember
    class FakeResponse:
        def __init__(self): self.sent=[]
        async def send_message(self, content, **kw): self.sent.append((content,kw))
        async def defer(self, **kw): self.sent.append(('deferred',kw))
    class FakeInteraction:
        guild_id = 123456789
        guild = FakeGuild()
        user = FakeMember()
        def __init__(self):
            self.response=FakeResponse()
            self.edits=[]
        async def edit_original_response(self, content): self.edits.append(content)
    class FakeClient:
        tree = FakeTree()
    prev = extension.app_commands, extension.discord
    extension.app_commands, extension.discord = FakeAppCommands(), FakeDiscord()
    try:
        srv = extension.register_rosehaven(FakeClient(), 123456789)
        # A separate instance was constructed; its ROOT/JOBS point to the same files.
        assert srv.registry['messages']
        reset_cmd=commands['publish_reset']
        interaction=FakeInteraction()
        asyncio.run(reset_cmd(interaction,'oops'))
        assert interaction.response.sent and not interaction.edits
        assert srv.registry['messages']
        interaction=FakeInteraction()
        asyncio.run(reset_cmd(interaction,'RESET'))
        assert any('Publication state reset' in text for text in interaction.edits)
        assert srv.registry['messages']=={}
    finally:
        extension.app_commands, extension.discord = prev
