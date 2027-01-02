"""The ``tool_call`` bridge of injected ``message_agent`` must unwrap onto its inline executor.

``message_agent`` is injected, never registered, so the deferral check rejects a bridge call as
"'message_agent' is not a known tool name" and the model retries the wrapper forever. An
authorized Bot Chat agent unwraps it; any other session keeps the wrapper (and its original
error).
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from agent.inline_tool_executors import ToolRoute, resolve_tool_executor
from agent.tool_executor import _parse_tool_call, _unwrap_tool_search_call

_BRIDGE = {
    "calls": [{
        "name": "message_agent",
        "arguments": {"target": "researcher", "message": "hi"},
    }],
}


class _FakeSessions:
    def __init__(self, title: str) -> None:
        self._title = title

    def get_title(self, _sid: str) -> str:
        return self._title


class _FakePersistence:
    def __init__(self, home: Path, title: str) -> None:
        self.scope = SimpleNamespace(profile_dir=home)
        self.sessions = _FakeSessions(title)


def _agent(tmp_path: Path, *, title: str = "Bot Chat", managed: bool = True) -> SimpleNamespace:
    home = tmp_path / ".hermes"
    if managed:
        profile = home / "profiles" / "researcher"
        profile.mkdir(parents=True, exist_ok=True)
        (profile / "profile.yaml").write_text(
            "ui_meta:\n  hermes-bots:\n    shape: cloud\n", encoding="utf-8")
    return SimpleNamespace(
        persistence=_FakePersistence(home, title),
        session_id="sess-1",
        _session_title_hint=None,
        _bot_mode_protocol=True,
        tools=[],
        valid_tool_names=set(),
        enabled_toolsets=None,
        disabled_toolsets=None,
    )


def test_authorized_bot_chat_bridge_unwraps_message_agent(tmp_path):
    agent = _agent(tmp_path)

    name, args, block = _unwrap_tool_search_call(agent, "tool_call", _BRIDGE)

    assert block is None
    assert name == "message_agent"
    assert args == {"target": "researcher", "message": "hi"}


def test_unauthorized_bridge_keeps_the_wrapper(tmp_path):
    ordinary = _agent(tmp_path, title="Ordinary chat")
    unmanaged = _agent(tmp_path / "other", managed=False)

    for agent in (ordinary, unmanaged):
        name, args, block = _unwrap_tool_search_call(agent, "tool_call", _BRIDGE)
        assert name == "tool_call"
        assert args is _BRIDGE
        assert block is None


def test_authorized_bridge_parses_to_message_agent(tmp_path):
    agent = _agent(tmp_path)
    tool_call = SimpleNamespace(function=SimpleNamespace(name="tool_call", arguments=json.dumps(_BRIDGE)))

    parsed = _parse_tool_call(agent, tool_call)

    assert parsed.parse_error is None
    assert parsed.name == "message_agent"
    assert parsed.args == {"target": "researcher", "message": "hi"}
    assert parsed.scope_block is None


def test_concurrent_path_keeps_message_agent_inline(tmp_path):
    route, executor = resolve_tool_executor(_agent(tmp_path), "message_agent")

    assert route is ToolRoute.INLINE
    assert executor is not None
