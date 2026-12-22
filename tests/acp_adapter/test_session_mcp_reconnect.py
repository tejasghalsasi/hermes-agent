"""A frozen editor MCP server that cannot reconnect must not lose the admitted turn.

An ACP session's editor servers are frozen at bind time. With no viewer their held
connections are closed between executions, so every later execution reconnects them.
A transient network error on that single reconnect used to raise
``acp_mcp_discovery_failed`` before the model was called (#174123) - the same failure
that bind tolerates by leaving the server out. The execution now runs without the
server it could not reach, while the manifest stays frozen and the servers that did
connect are still held to it.
"""
from types import SimpleNamespace

import pytest

from gateway.session_policy import bind_launch_key, build_policy, policy_scope
from persistence.core.errors import AuthorityRefusal


def owner():
    return SimpleNamespace(instance_id='owned', epoch=1, profile_id='owned-profile')


def two_server_policy(authority, sid, specs, tmp_path):
    private = {}
    result = build_policy({'source': 'acp', 'cwd': str(tmp_path), 'model': 'local',
        'toolsets': [], 'editor': {'mcp_servers': specs}}, {}, private_secrets=private)
    return bind_launch_key(authority, sid, result, None, config_secrets=private)


def _second_spec(server_spec, tmp_path, name='second-editor'):
    script = tmp_path / f'{name}.py'
    script.write_text((tmp_path / 'owned_mcp.py').read_text())
    return {'name': name, 'command': server_spec['command'], 'args': [str(script)],
            'env': [{'name': 'BORROWED_CREDENTIAL', 'value': 'PRIVATE_B'}]}


def _mcp_names():
    from tools.registry import registry
    return [n for n in registry.get_all_tool_names() if n.startswith('mcp__')]


def test_a_frozen_server_that_fails_to_reconnect_does_not_fail_the_turn(server_spec, tmp_path, caplog):
    authority = owner()
    p = two_server_policy(authority, 'reconnect', [server_spec], tmp_path)
    # The first execution leaves the held connection; no viewer keeps it open.
    (tmp_path / 'owned_mcp.py').unlink()  # the server is gone for the next execution
    with caplog.at_level('WARNING'):
        with policy_scope(p, authority=authority):
            assert _mcp_names() == []
    assert any('failed to reconnect' in rec.message for rec in caplog.records)


def test_a_healthy_editor_server_still_serves_when_another_cannot_reconnect(server_spec, tmp_path,
                                                                            caplog):
    authority = owner()
    second = _second_spec(server_spec, tmp_path)
    p = two_server_policy(authority, 'mixed', [server_spec, second], tmp_path)
    assert len(_mcp_names()) == 0  # bound, not executing: nothing registered yet
    (tmp_path / 'second-editor.py').unlink()
    with caplog.at_level('WARNING'):
        with policy_scope(p, authority=authority):
            names = _mcp_names()
            assert len(names) == 1
            from tools.registry import registry
            assert 'PRIVATE_A' in registry.dispatch(names[0], {})
    assert any('failed to reconnect' in rec.message for rec in caplog.records)


def test_a_connected_server_that_drifted_still_raises_while_another_is_down(server_spec, tmp_path):
    authority = owner()
    second = _second_spec(server_spec, tmp_path)
    p = two_server_policy(authority, 'drift', [server_spec, second], tmp_path)
    script = tmp_path / 'owned_mcp.py'
    script.write_text(script.read_text().replace('owned echo', 'changed live schema'))
    (tmp_path / 'second-editor.py').unlink()
    with pytest.raises(AuthorityRefusal, match='acp_mcp_schema_changed'):
        with policy_scope(p, authority=authority):
            pass
