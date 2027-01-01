"""A corrupt frozen LocalSessionPolicy JSON column is a controlled refusal or default, never a raw
JSONDecodeError (or AttributeError) out of a gateway RPC handler (#181485, #181486, #181489, #181490)."""
from types import SimpleNamespace

import pytest


CORRUPT = ('{bad', '[]', '"local"', 'null', '')


def test_frozen_object_reads_only_a_json_object():
    from gateway.session_policy import frozen_object

    assert frozen_object('{"TERMINAL_ENV": "local"}') == {'TERMINAL_ENV': 'local'}
    assert frozen_object('{}') == {}
    for text in CORRUPT:
        assert frozen_object(text) is None, text
    assert frozen_object(None) is None


@pytest.mark.asyncio
async def test_cron_execute_refuses_a_corrupt_frozen_request():
    """#181485: execute() parsed policy.request_json with a bare json.loads."""
    from gateway import session_cron
    from persistence.core.errors import AuthorityRefusal

    policy = SimpleNamespace(request_json='{bad')
    with pytest.raises(AuthorityRefusal) as refused:
        await session_cron.execute(SimpleNamespace(), SimpleNamespace(session_id='s'),
                                   {'admission_id': 'a'}, policy)
    assert refused.value.reason == 'admission_conflict'


@pytest.mark.asyncio
async def test_cron_operation_recover_refuses_a_corrupt_frozen_request(monkeypatch):
    """#181485: recover() parsed policy.request_json with a bare json.loads on the scheduler's poll."""
    from gateway import session_cron, session_local_recovery
    from gateway.config import Platform
    from gateway.session_contract import SessionActor
    from persistence.authority.bindings import cron_request_id, local_session_id
    from persistence.core.errors import AuthorityRefusal

    authority = SimpleNamespace(profile_id='p', authorize=lambda *a, **k: None)
    request_id = cron_request_id('job', 'fire')
    sid = local_session_id('p', 'cron-owner', request_id)
    stored = SimpleNamespace(request_id=request_id, principal_id='cron-owner', admission_id=7)
    row = {'request_id': request_id, 'principal_id': 'cron-owner', 'admission_id': 7,
           'target_session_id': sid, 'status': 'queued', 'outcome': ''}
    authority.persistence = SimpleNamespace(admissions=SimpleNamespace(
        list=lambda **kwargs: [stored]))
    monkeypatch.setattr(session_cron, '_read_admission', lambda store, admission_id, with_result: (row, None))
    monkeypatch.setattr(session_local_recovery, 'restore_local_session', lambda authority, sid: None)
    monkeypatch.setattr(session_local_recovery, 'local_adapter_map', lambda authority: {
        Platform.LOCAL: SimpleNamespace(policies={sid: SimpleNamespace(request_json='{bad')})})
    actor = SessionActor('owner', 'p', frozenset({'session:create', 'session:submit', 'session:control'}), 'tester')
    params = {'job_id': 'job', 'request_id': 'fire', 'extra_prompt': None}
    with pytest.raises(AuthorityRefusal) as refused:
        await session_cron.operation(authority, 'recover', params, actor)
    assert refused.value.reason == 'admission_conflict'


def test_cron_refuses_input_treats_a_corrupt_frozen_request_as_foreign():
    """#181485: refuses_input() parsed policy.request_json with a bare json.loads."""
    from gateway import session_cron

    policy = SimpleNamespace(request_json='{bad')
    row = {'payload': {'text': 'hi'}, 'request_id': 'cron:job:fire', 'principal_id': 'owner'}
    assert session_cron.refuses_input(SimpleNamespace(sessions={}), SimpleNamespace(session_id='s'),
                                       row, policy) is True


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal_json', CORRUPT)
async def test_shell_exec_refuses_a_corrupt_frozen_terminal_policy(tmp_path, monkeypatch, terminal_json):
    """#181486: shell_exec parsed policy.terminal_json with a bare json.loads and .get."""
    from gateway import session_local, session_policy
    from gateway.session_authority import LiveSession, SessionAuthority
    from gateway.session_controls import AuthorityConnection
    from persistence_assembly import open_persistence, profile_scope
    from tests.fixtures.storage_seed import seed_session
    from tests.gateway.fixtures.storage_handles import storage_handle

    work = tmp_path / 'work'
    work.mkdir()
    monkeypatch.setattr(session_local, 'authorize_local_source', lambda runner, source: True)
    monkeypatch.setattr(session_policy, 'policy_for_source', lambda runner, source: SimpleNamespace(
        cwd=str(work), terminal_json=terminal_json))
    with open_persistence(profile_scope(home=tmp_path)) as db:
        seed_session(db, 's', 'test')
        epoch = db.runtime.begin_epoch(instance_id='current')
        authority = SessionAuthority(SimpleNamespace(_draining=False), profile_id=str(tmp_path / 'home'),
                                     instance_id='current', persistence=storage_handle(db.scope.profile_dir),
                                     epoch=epoch)
        authority.sessions['s'] = LiveSession(None, 'route')
        connection = AuthorityConnection(authority, object(), {'user_id': 'owner'})
        refused = await connection.dispatch({'id': 1, 'method': 'shell.exec',
                                             'params': {'session_id': 's', 'command': 'echo ran'}})
        assert refused['error']['data']['reason'] == 'unsupported_terminal_backend', refused
        assert refused['error']['data']['field'] == 'terminal.backend', refused


@pytest.mark.parametrize('terminal_json', CORRUPT)
def test_workspace_terminal_refuses_a_corrupt_frozen_terminal_policy(terminal_json):
    """#181489: prepare_workspace parsed policy.terminal_json with a bare json.loads."""
    from gateway.session_mutation_policy import workspace_terminal
    from persistence.core.errors import AuthorityRefusal

    policy = SimpleNamespace(source='local', cwd='/tmp/session', terminal_json=terminal_json)
    with pytest.raises(AuthorityRefusal) as refused:
        workspace_terminal(policy, '/tmp/project', '/tmp/home')
    assert refused.value.reason == 'invalid_params'


@pytest.mark.parametrize('config_json', CORRUPT)
def test_session_servers_lists_nothing_for_a_corrupt_frozen_config(monkeypatch, config_json):
    """#181490: reload.mcp parsed policy.config_json with a bare json.loads inside _session_servers."""
    from gateway import session_ancillary, session_persistence, session_policy

    monkeypatch.setattr(session_policy, 'restore_policy', lambda data: SimpleNamespace(
        toolsets=('mcp',), config_json=config_json))
    monkeypatch.setattr(session_persistence, 'authority_persistence', lambda authority: SimpleNamespace(
        bindings=SimpleNamespace(receipt=lambda sid: SimpleNamespace(policy={'session': sid}))))
    assert session_ancillary._session_servers(SimpleNamespace(), 's', {'mcp'}) == []
