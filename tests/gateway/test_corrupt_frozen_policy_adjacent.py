"""Adjacent corrupt frozen-policy sites: migration helpers and LocalSessionPolicy properties."""
from dataclasses import replace
from types import SimpleNamespace

from gateway.session_policy import build_policy


def _policy(tmp_path, **overrides):
    return replace(
        build_policy({'cwd': str(tmp_path), 'model': 'm'}, {}),
        **overrides,
    )


def test_desktop_bot_chat_ignores_corrupt_request_or_config_json(tmp_path, monkeypatch):
    from gateway import session_local_migration

    monkeypatch.setattr(session_local_migration, 'canonical_bot_chat', lambda *a, **k: True)
    monkeypatch.setattr(
        session_local_migration,
        'authority_persistence',
        lambda authority: SimpleNamespace(sessions=SimpleNamespace()),
    )
    for field, raw in (('request_json', '{bad'), ('config_json', '{bad'), ('request_json', '[]')):
        policy = _policy(tmp_path, **{field: raw})
        assert session_local_migration.desktop_bot_chat(None, 'sid', policy) is policy


def test_trial_chat_returns_false_on_corrupt_config_or_request_json():
    from gateway import session_local_migration

    for field, raw in (('config_json', '{bad'), ('request_json', '{bad'),
                       ('config_json', '[]'), ('request_json', '[]')):
        values = {'follows_profile': True, 'config_json': '{}', 'request_json': '{}'}
        values[field] = raw
        policy = SimpleNamespace(**values)
        assert session_local_migration.trial_chat(None, 'sid', policy) is False


def test_session_policy_properties_tolerate_corrupt_columns(tmp_path):
    bad_request = _policy(tmp_path, request_json='{bad')
    assert bad_request.follows_profile is False
    assert bad_request.follows_mcp is False
    assert isinstance(bad_request.config(), dict)

    bad_request_list = _policy(tmp_path, request_json='[]')
    assert bad_request_list.follows_profile is False
    assert bad_request_list.follows_mcp is False

    bad_config = _policy(tmp_path, config_json='{bad')
    assert bad_config.follows_profile is False
    assert isinstance(bad_config.config(), dict)

    bad_both = _policy(tmp_path, request_json='{bad', config_json='{bad')
    assert bad_both.follows_profile is False
    effective, model = bad_both.effective()
    assert isinstance(effective, dict)
    assert model == 'm'
