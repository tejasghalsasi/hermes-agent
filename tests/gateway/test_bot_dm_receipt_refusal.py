"""A Bot Chat delivery to a local receipt whose minting path was rewritten is a definite no-send.

The receipt hashes ``(profile_id, principal_id, request_id)`` into its ``local-...`` session id.
A home-path rewrite changes ``profile_id``/``request_id`` so the session id no longer derives from
them. ``owned_receipt`` refuses the identity check before any admission; the RPC error must name
that check (not bare ``storage_unavailable``) and mark the refusal pre-admission, and
``message_agent`` must report a safe-to-resend no-send instead of the ambiguous "Do not resend".
"""
import asyncio
import json
from types import SimpleNamespace

import pytest
import pytest_asyncio

from tests.fixtures.storage_holder import policy_key

KEY = 'a' * 32


@pytest_asyncio.fixture
async def refused(tmp_path, monkeypatch):
    from gateway import run
    from gateway.config import GatewayConfig
    from gateway.session import SessionStore
    from gateway.session_authority import initialize_session_authority
    from gateway.session_controls import AuthorityConnection
    from gateway.session_local import create_local_session
    from gateway.session_persistence import authority_persistence
    from hermes_cli import gateway_runtime
    from hermes_cli.gateway_client import rpc_error
    from bots import live_delivery as bot_live_delivery, dm_delivery as bot_mode_dm

    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setattr(run, '_load_gateway_config', lambda: {'platform_toolsets': {'cli': []}})
    store = SessionStore(tmp_path / 'sessions', GatewayConfig())
    db = store.persistence
    runner = SimpleNamespace(session_store=store, _session_db=db, adapters={}, _draining=False,
                             _evict_cached_agent=lambda route: None)
    runner._adapter_for_source = lambda source: runner.adapters.get(source.platform)
    authority = await initialize_session_authority(runner, profile_id='default', instance_id='fixture')
    connection = AuthorityConnection(authority, object(), {
        'user_id': 'uid:1000', 'provider': 'local', 'profile_id': 'default', 'instance_id': 'fixture',
        'capabilities': ['session:read', 'session:submit', 'session:create']})
    monkeypatch.setattr(connection, '_sibling_for', lambda profile: None)
    ref = create_local_session(authority, connection.actor, {
        'request_id': 'bot-chat:default', 'source': 'gui', 'cwd': str(tmp_path),
        'model': 'frozen', 'toolsets': []})
    handle = authority_persistence(authority)
    handle.sessions.set_title(ref.session_id, 'Bot Chat')
    # A home-path rewrite across state_meta changes the two minting-path fields: the stored
    # local session id no longer hashes from (profile_id, principal_id, request_id).
    key = policy_key(ref.session_id)
    receipt = json.loads(handle.state_meta.get(key))
    moved = str(tmp_path / 'moved-home')
    receipt['profile_id'] = moved
    receipt['request_id'] = 'bot-chat:' + moved
    handle.state_meta.set(key, json.dumps(receipt))
    loop = asyncio.get_running_loop()

    def rpc(method):
        def call(home, params):
            frame = asyncio.run_coroutine_threadsafe(
                connection.dispatch({'id': 1, 'method': method, 'params': params}), loop).result()
            if 'error' in frame:
                raise rpc_error(frame['error'])
            return frame['result']
        return call

    monkeypatch.setattr(bot_live_delivery, 'authority_delivery', rpc('bot_relay.deliver'))
    monkeypatch.setattr(bot_live_delivery, 'authority_settle', rpc('bot_relay.settle'))
    monkeypatch.setattr(gateway_runtime, 'discover_gateway_endpoint', lambda home, timeout: SimpleNamespace(
        state='ready', endpoint=SimpleNamespace(instance_id='fixture')))
    dm_dir = tmp_path / 'dm'
    dm_dir.mkdir(mode=0o700)
    monkeypatch.setattr(bot_mode_dm, '_dm_dir', lambda: dm_dir)
    monkeypatch.setattr(bot_mode_dm, '_spawn_delivery', lambda command, label, **kwargs: '{}')
    try:
        yield SimpleNamespace(authority=authority, db=db, home=tmp_path, dm_dir=dm_dir, connection=connection)
    finally:
        store.close_all_db_handles()


@pytest.mark.asyncio
async def test_receipt_identity_refusal_names_check_and_is_pre_admission(refused):
    frame = await refused.connection.dispatch({
        'id': 1, 'method': 'bot_relay.deliver',
        'params': {'id': KEY, 'profile': 'default', 'message': 'ping'}})
    assert 'error' in frame, frame
    error = frame['error']
    assert error['message'] == 'storage_unavailable', error
    assert error['data'].get('field') == 'receipt', error
    assert error['data'].get('detail') == 'identity mismatch', error
    assert error['data'].get('admitted') is False, error


@pytest.mark.asyncio
async def test_message_agent_reports_safe_resend_for_refused_target_receipt(refused):
    from bots import dm_delivery as bot_mode_dm

    raw = await asyncio.to_thread(
        bot_mode_dm._start_delivery, ['hermes', '-p', 'default'], 'ping', '@default',
        stdin_file=False, task_id=None, agent=None, profile_home=refused.home)
    payload = json.loads(raw)
    assert payload.get('reason') == 'runtime_unavailable', payload
    assert 'NOT sent' in payload['error'] and 'safe to resend' in payload['error'], payload
    assert 'Do not resend' not in payload['error'], payload
    assert 'identity mismatch' in payload['error'], payload
    assert sorted(path.name for path in refused.dm_dir.iterdir()) == []
    assert refused.db.admissions.list(session_id='', pending_only=False) == []
