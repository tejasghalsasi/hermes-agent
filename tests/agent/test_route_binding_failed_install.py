"""A fallback install that fails mid-swap puts the agent back on the route it left.

``bind_route_entry`` writes the new route's identity, clears the transport cache and resets the
route verdicts before its install try. The snapshot undo only runs when a pre-swap snapshot was
recorded: an agent already on a fallback (the second hop in a chain), or a snapshot build that
failed, leaves every pre-try write in place after the raise, and ``try_activate_fallback``
catches the exception and tries the next candidate on that torn route.
"""

import sys
from types import SimpleNamespace

import pytest

from agent.route_binding import RouteEntryClient, bind_route_entry
from agent.route_verdicts import ROUTE_REJECTION_FIELDS

_LIVE_CLIENT = object()
_FALLBACK_CLIENT = SimpleNamespace(base_url="https://fallback.example/v1")
_ENTRY = {"provider": "fallback-provider", "model": "fallback-model"}


def _agent(**overrides):
    fields = dict(
        model="live-model",
        provider="live-provider",
        requested_provider="live-provider",
        base_url="https://live.example/v1",
        api_mode="chat_completions",
        api_key="live-key",
        client=_LIVE_CLIENT,
        _client_kwargs={"api_key": "***", "base_url": "https://live.example/v1"},
        _config_context_length=128_000,
        _reasoning_echo_flag=False,
        _transport_cache={"cached": True},
        _fallback_activated=False,
        _route_pool_choice=None,
        _explicit_route_api_key=None,
        _explicit_route_entry=None,
        _credential_pool="live-pool",
        _credential_pool_entry_id="live-entry",
        _route_visit=4,
        _disable_streaming=True,
        _disable_streaming_seed=False,
        _codex_reasoning_replay_enabled=False,
        _codex_reasoning_replay_rejected=True,
        _reasoning_effort_levels=("high",),
        _use_prompt_caching=True,
        _use_native_cache_layout=False,
        _anthropic_prompt_cache_policy=lambda **kw: (False, False),
        _ensure_lmstudio_runtime_loaded=lambda: None,
        _primary_runtime=None,
    )
    for name in ROUTE_REJECTION_FIELDS:
        fields[name] = name == "_stream_options_unsupported"
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _patch_bind(monkeypatch, *, fail_rebind):
    route = RouteEntryClient(
        client=_FALLBACK_CLIENT, model="fallback-model", api_mode_explicit=True,
        api_mode="chat_completions", pool_choice=None,
    )
    monkeypatch.setattr("agent.route_binding.resolve_route_entry_client", lambda *a, **kw: route)

    def _rebind(agent, provider, model, pool):
        agent._credential_pool = "fallback-pool"
        if fail_rebind:
            raise OSError("credential pool store unavailable")

    monkeypatch.setattr("agent.chat_completion_helpers._rebind_fallback_credential_pool", _rebind)


def _assert_live_route_intact(agent):
    assert agent.model == "live-model"
    assert agent.provider == "live-provider"
    assert agent.requested_provider == "live-provider"
    assert agent.base_url == "https://live.example/v1"
    assert agent.api_mode == "chat_completions"
    assert agent.client is _LIVE_CLIENT
    assert agent.api_key == "live-key"
    assert agent._client_kwargs == {"api_key": "***", "base_url": "https://live.example/v1"}
    assert agent._config_context_length == 128_000
    assert agent._reasoning_echo_flag is False
    assert agent._explicit_route_api_key == "live-explicit-key"
    assert agent._explicit_route_entry is None
    assert agent._route_pool_choice == "previous-choice"
    assert agent._credential_pool == "live-pool"
    assert agent._credential_pool_entry_id == "live-entry"
    assert agent._transport_cache == {"cached": True}
    assert agent._route_visit == 4
    assert agent._stream_options_unsupported is True
    assert agent._reasoning_effort_levels == ("high",)
    assert agent._disable_streaming is True
    assert agent._codex_reasoning_replay_enabled is False
    assert agent._codex_reasoning_replay_rejected is True


def test_failed_second_fallback_hop_restores_the_route_it_left(monkeypatch):
    """The realistic path: the agent is already on fallback 1, fallback 2's bind raises, and
    ``try_activate_fallback`` continues with the next candidate from a torn route."""
    agent = _agent(
        _fallback_activated=True, _route_pool_choice="previous-choice",
        _explicit_route_api_key="live-explicit-key",
    )
    _patch_bind(monkeypatch, fail_rebind=True)
    with pytest.raises(OSError):
        bind_route_entry(agent, _ENTRY, "fallback-provider", "fallback-model")
    _assert_live_route_intact(agent)
    assert agent._fallback_activated is True


def test_failed_install_without_a_usable_snapshot_restores_the_route(monkeypatch):
    """When the pre-swap snapshot cannot be built the capture returns None; the direct fields
    the swap wrote before the try must still come back."""
    def _no_snapshot(*_args, **_kwargs):
        raise RuntimeError("snapshot unavailable")

    monkeypatch.setattr("agent.primary_runtime_snapshot._build_primary_runtime_snapshot", _no_snapshot)
    agent = _agent(
        _fallback_activated=False, _route_pool_choice="previous-choice",
        _explicit_route_api_key="live-explicit-key",
    )
    _patch_bind(monkeypatch, fail_rebind=True)
    with pytest.raises(OSError):
        bind_route_entry(agent, _ENTRY, "fallback-provider", "fallback-model")
    _assert_live_route_intact(agent)
    assert agent._fallback_activated is False


def test_a_route_verdicts_stub_without_the_field_tuple_does_not_break_the_bind(monkeypatch):
    """The posted repro stubs agent.route_verdicts without ROUTE_VERDICT_FIELDS: the capture is
    best-effort and the rollback still lands on the route the agent was on."""
    stub = SimpleNamespace(reset_route_verdicts=lambda a: None, save_primary_route_verdicts=lambda a: None)
    monkeypatch.setitem(sys.modules, "agent.route_verdicts", stub)
    agent = _agent(
        _fallback_activated=False, _route_pool_choice="previous-choice",
        _explicit_route_api_key="live-explicit-key",
    )
    _patch_bind(monkeypatch, fail_rebind=True)
    with pytest.raises(OSError):
        bind_route_entry(agent, _ENTRY, "fallback-provider", "fallback-model")
    _assert_live_route_intact(agent)
    assert agent._fallback_activated is False


def test_a_successful_install_keeps_the_new_route(monkeypatch):
    def _swap(agent, client, provider, model, base_url, api_mode):
        agent.client = client
        agent.api_key = "fallback-key"
        agent._client_kwargs = {"api_key": "fallback-key", "base_url": base_url}

    monkeypatch.setattr("agent.client_lifecycle._swap_fallback_clients", _swap)
    monkeypatch.setattr("agent.chat_completion_helpers._update_fallback_context_compressor", lambda a: None)
    monkeypatch.setattr("agent.chat_completion_helpers._reresolve_fallback_reasoning_config", lambda a: None)
    monkeypatch.setattr("agent.chat_completion_helpers._rescope_fallback_extra_body", lambda *a: None)
    monkeypatch.setattr("agent.agent_runtime_helpers.sync_credential_pool_entry_id", lambda a: None)
    agent = _agent(_route_pool_choice="previous-choice")
    _patch_bind(monkeypatch, fail_rebind=False)
    assert bind_route_entry(agent, _ENTRY, "fallback-provider", "fallback-model") == ("live-model", "live-provider")
    assert agent.model == "fallback-model"
    assert agent.provider == "fallback-provider"
    assert agent.base_url == "https://fallback.example/v1"
    assert agent.client is _FALLBACK_CLIENT
    assert agent.api_key == "fallback-key"
    assert agent._fallback_activated is True
    assert agent._explicit_route_entry is _ENTRY
    assert agent._route_pool_choice is None
    assert agent._credential_pool == "fallback-pool"
