"""Corrupt frozen-policy JSON must not leak JSONDecodeError from the #181729 #181730 #181732 #181734 sites."""
from types import SimpleNamespace

import pytest

from persistence.core.errors import AuthorityRefusal


def _authority(tmp_path):
    return SimpleNamespace(
        runner=SimpleNamespace(_peek_session_state=lambda route: None),
        profile_id=str(tmp_path),
        sessions={},
        agent=lambda ref: None,
    )


def test_181729_lazy_model_and_session_info_ignore_corrupt_request_json(tmp_path, monkeypatch):
    from gateway import session_local
    from hermes_cli import anon_auth

    monkeypatch.setattr(anon_auth, 'free_tier_route', lambda: True)
    policy = SimpleNamespace(
        effective=lambda authority, secrets=False: ({'model': {'provider': 'auto'}}, 'pick'),
        source='gui',
        platform='desktop',
        cwd=str(tmp_path),
        request_json='{bad',
        terminal_json='{bad',
        edit_approval_policy='ask',
        client_env_remote=False,
    )
    authority = _authority(tmp_path)

    # _lazy_model must behave like an empty request, not raise.
    assert session_local._lazy_model(authority, policy) == anon_auth.GUEST_MODEL

    # local_session_info's terminal_backend and launch_request reads must not leak either.
    live = SimpleNamespace(
        source=SimpleNamespace(platform=SimpleNamespace(value='desktop')),
        route='route',
        local_pick=None,
    )
    authority.sessions['sid'] = live
    monkeypatch.setattr('gateway.session_policy.policy_for_source', lambda runner, source: policy)
    monkeypatch.setattr('gateway.session_authorities.served_profile_name', lambda profile: 'default')
    monkeypatch.setattr(session_local, '_session_provider', lambda authority, agent, policy: '')
    monkeypatch.setattr(session_local, '_resolve_session_effort_fields', lambda *a, **k: {})
    monkeypatch.setattr(session_local, 'project_plugins_warning', lambda policy: None)
    monkeypatch.setattr(session_local, '_classic_cli_fields', lambda *a, **k: {})
    monkeypatch.setattr('gateway.session_client.policy_client', lambda policy: None)
    monkeypatch.setattr('gateway.session_approval_mode.profile_approval_mode', lambda authority: 'manual')

    info = session_local.local_session_info(authority, SimpleNamespace(session_id='sid'))
    assert info['terminal_backend'] == 'local'
    assert info['launch_request'] == {}


def test_181730_follow_bot_chat_returns_policy_on_corrupt_request_or_config(monkeypatch):
    from gateway import session_local_migration

    for field in ('request_json', 'config_json'):
        policy = SimpleNamespace(
            follows_profile=False,
            ignore_user_config=False,
            request_json='{bad' if field == 'request_json' else '{}',
            config_json='{bad' if field == 'config_json' else '{}',
        )
        if field == 'config_json':
            owner = SimpleNamespace(title='Bot Chat', model_config=None)
            store = SimpleNamespace(sessions=SimpleNamespace(
                get=lambda sid: owner,
                get_by_title=lambda title: None,
            ))
            monkeypatch.setattr(session_local_migration, 'authority_persistence', lambda authority: store)
        assert session_local_migration.follow_bot_chat(None, 'sid', policy, {}) is policy


def test_181732_local_backend_returns_false_on_corrupt_terminal_policy():
    from gateway.session_terminal_cwd import _local_backend

    for raw in ('{bad', '[]', '"local"', None, ''):
        assert _local_backend(SimpleNamespace(terminal_json=raw)) is False
    assert _local_backend(SimpleNamespace(terminal_json='{"TERMINAL_ENV": "local"}')) is True
    assert _local_backend(SimpleNamespace(terminal_json='{"TERMINAL_ENV": "docker"}')) is False


def test_181732_restore_turn_cwd_skips_corrupt_terminal_policy(tmp_path):
    from gateway.session_terminal_cwd import restore_turn_cwd

    key = 'session-key'
    entry = SimpleNamespace(metadata={}, created_at='t0')
    runner = SimpleNamespace(session_store=SimpleNamespace(_entries={key: entry}))
    policy = SimpleNamespace(terminal_json='{bad')

    assert restore_turn_cwd(runner, key, policy) is None


def test_181734_checkpoint_access_refuses_corrupt_terminal_policy(monkeypatch):
    from gateway import session_tui_ops

    policy = SimpleNamespace(config=lambda *a, **k: {}, terminal_json='{bad', cwd='/tmp')
    monkeypatch.setattr('gateway.session_policy.policy_for_source', lambda runner, source: policy)
    monkeypatch.setattr('gateway.session_ancillary.physical_target', lambda authority, ref: 's1')
    monkeypatch.setattr('gateway.run._checkpoint_agent_kwargs', lambda config: {'checkpoints_enabled': False})
    authority = SimpleNamespace(profile_id='/tmp', runner=None)
    live = SimpleNamespace(source=object())
    ref = SimpleNamespace(session_id='s1')

    with pytest.raises(AuthorityRefusal) as refused:
        session_tui_ops.checkpoint_access(authority, live, ref)
    assert refused.value.reason == 'unsupported_terminal_backend'
    assert refused.value.field == 'terminal.backend'
