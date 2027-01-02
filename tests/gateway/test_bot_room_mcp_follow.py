"""#179669: a hosted Group Chat member follows newly added ``mcp_servers`` on its next turn,
while its other toolsets/approvals stay frozen and ``platform_toolsets``/``no_mcp`` still gate MCP.
"""
from dataclasses import replace

import pytest


def _room_policy():
    from gateway.session_policy import build_policy
    config = {
        'model': {'default': 'fixture'},
        'platform_toolsets': {'cli': ['hermes-cli']},
        'mcp_servers': {'old_server': {'command': 'old-server'}},
    }
    policy = build_policy({'source': 'gui'}, config)
    return replace(policy, source='bot_room', platform='bot_room',
                   toolsets=tuple(sorted(set(policy.toolsets) | {'bot_room'})))


def _live_config(servers, *, cli_toolsets=None):
    return {
        'model': {'default': 'fixture'},
        'platform_toolsets': {'cli': cli_toolsets or ['hermes-cli']},
        'mcp_servers': servers,
    }


def test_room_member_follows_new_mcp_server_on_next_turn(hosted_owner, monkeypatch):
    from gateway import run
    from gateway.session_policy import profile_read_scope

    authority, _loop, _principal, _agent = hosted_owner
    policy = _room_policy()
    assert 'old_server' in policy.toolsets and 'bot_room' in policy.toolsets
    live = _live_config({'old_server': {'command': 'old-server'},
                         'new_server': {'command': 'new-server'}})
    monkeypatch.setattr(run, '_load_gateway_config', lambda *_a, **_k: live)

    with profile_read_scope(policy, authority, for_turn=True):
        cfg = policy.config(authority, secrets=False)
        toolsets = policy.current_toolsets(cfg)

    assert set(cfg['mcp_servers']) == {'old_server', 'new_server'}
    assert 'new_server' in toolsets
    assert 'old_server' in toolsets
    # The room's existing non-MCP tool surfaces remain intact and frozen.
    assert {'bot_room', 'terminal', 'file'}.issubset(set(toolsets))


def test_room_member_no_mcp_and_frozen_platform_toolsets_are_respected(hosted_owner, monkeypatch):
    from gateway import run
    from gateway.session_policy import profile_read_scope

    authority, _loop, _principal, _agent = hosted_owner
    policy = _room_policy()
    # A changed profile platform allowlist must not widen the frozen room toolsets; only MCP moves.
    live = _live_config({'old_server': {'command': 'old-server'},
                         'new_server': {'command': 'new-server'}},
                        cli_toolsets=['hermes-cli'])
    live['platform_toolsets']['cli'] = ['hermes-cli', 'no_mcp']
    monkeypatch.setattr(run, '_load_gateway_config', lambda *_a, **_k: live)

    with profile_read_scope(policy, authority, for_turn=True):
        cfg = policy.config(authority, secrets=False)
        toolsets = policy.current_toolsets(cfg)

    assert 'new_server' not in toolsets and 'old_server' not in toolsets
    assert {'bot_room', 'terminal', 'file'}.issubset(set(toolsets))


def test_explicit_mcp_only_refresh_accepts_a_room_member(hosted_owner, monkeypatch):
    """The owner-side reload.mcp path commits a new MCP generation for an idle bot_room session."""
    from gateway import run
    from gateway.session_hosted_rpc import HostedRoomAuthorityRPC
    from gateway.session_policy_refresh import _prepare

    authority, loop, principal, _agent = hosted_owner
    old_live = _live_config({'old_server': {'command': 'old-server'}})
    monkeypatch.setattr(run, '_load_gateway_config', lambda *_a, **_k: old_live)
    rpc = HostedRoomAuthorityRPC(authority, loop, room_id='room', member_id='member', profile='owned',
                                 principal=principal, authorize=lambda *_a: True)
    sid = rpc.create(profile='owned', source='bot_room', title='Group: room')['session_id']
    new_live = _live_config({'old_server': {'command': 'old-server'},
                             'new_server': {'command': 'new-server'}})
    monkeypatch.setattr(run, '_load_gateway_config', lambda *_a, **_k: new_live)

    prepared = _prepare(authority, sid, mcp_only=True)

    assert prepared is not None
    _stored, old, policy, _secrets, replaced, _generation = prepared
    assert old.source == 'bot_room' and 'mcp_servers' in replaced
    assert 'new_server' in policy.toolsets and 'old_server' in policy.toolsets
    assert {'bot_room', 'terminal', 'file'}.issubset(set(policy.toolsets))
