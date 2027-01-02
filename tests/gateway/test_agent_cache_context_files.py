"""#179375: editing SOUL.md must rebuild the cached gateway agent and request a prompt refresh."""
import json
import threading
from types import SimpleNamespace

import pytest


def _make_turn(tmp_path, monkeypatch, *, persistence=None):
    from gateway.run import GatewayRunner
    from gateway.run_turn_runner import TurnRunner

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    runner = GatewayRunner.__new__(GatewayRunner)
    runner._agent_cache = {}
    runner._agent_cache_lock = threading.Lock()
    runner._refresh_fallback_model = lambda: None
    runner._idle_compact_after_for_source = lambda *_: 0
    runner._enforce_agent_cache_cap = lambda: None
    if persistence is not None:
        runner.session_store = SimpleNamespace(persistence=persistence)
    ctx = SimpleNamespace(session_key="gateway-chat", session_id="chat", source=None, _interrupt_depth=0,
                          user_config={}, enabled_toolsets=[], interim_assistant_messages_enabled=False)
    turn = TurnRunner(runner, ctx)
    route = {"model": "test-model", "runtime": {"provider": "openrouter", "base_url": "", "api_mode": ""}}
    return turn, route


def _resolve(turn, route):
    return turn._resolve_turn_agent(route, "gateway", "", 10, None, {})


def _stub_fresh_build(turn):
    fresh = SimpleNamespace(model="test-model", compression_idle_compact_after_seconds=0)
    turn._build_fresh_agent = lambda *a, **k: fresh
    turn._release_evicted_agent = lambda *a, **k: None
    return fresh


class _Sessions:
    def __init__(self, row):
        self.row = row
        self.refresh_requests = []
        self.patches = []

    def list_row(self, session_id):
        return self.row

    def request_prompt_refresh(self, session_id=None):
        self.refresh_requests.append(session_id)
        return len(self.refresh_requests)

    def patch_model_config(self, session_id, patch):
        self.patches.append((session_id, dict(patch)))
        cfg = json.loads(self.row.model_config)
        cfg.update(patch)
        self.row.model_config = json.dumps(cfg)


class _Store:
    def __init__(self, row):
        self.sessions = _Sessions(row)


def _row():
    return SimpleNamespace(message_count=0, system_prompt="old prompt with old SOUL",
                           model_config=json.dumps({}))


def test_editing_soul_md_rebuilds_the_cached_agent(tmp_path, monkeypatch):
    soul = tmp_path / "SOUL.md"
    soul.write_text("Always answer in haiku.\n", encoding="utf-8")
    turn, route = _make_turn(tmp_path, monkeypatch)
    first = _stub_fresh_build(turn)
    agent, reused = _resolve(turn, route)
    assert reused is False and agent is first
    _, reused = _resolve(turn, route)
    assert reused is True, "unchanged SOUL.md must keep the cached agent"

    soul.write_text("Answer in plain English.\n", encoding="utf-8")
    fresh = _stub_fresh_build(turn)
    agent, reused = _resolve(turn, route)
    assert reused is False, "editing SOUL.md must rebuild the cached agent"
    assert agent is fresh


def test_editing_soul_md_requests_prompt_refresh_for_stored_prompt(tmp_path, monkeypatch):
    soul = tmp_path / "SOUL.md"
    soul.write_text("Always answer in haiku.\n", encoding="utf-8")
    row = _row()
    store = _Store(row)
    turn, route = _make_turn(tmp_path, monkeypatch, persistence=store)
    _stub_fresh_build(turn)

    _resolve(turn, route)

    assert store.sessions.refresh_requests == ["chat"], "a stale stored prompt must be refreshed"
    assert store.sessions.patches and "context_files_digest" in store.sessions.patches[-1][1]

    # A second turn with no file edit must not request another prompt-cache-breaking refresh.
    _resolve(turn, route)
    assert store.sessions.refresh_requests == ["chat"]
