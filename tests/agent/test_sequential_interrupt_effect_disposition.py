"""A sequential KeyboardInterrupt must mark the in-flight tool's effect unknown, not none.

The handler may have completed a side effect before raising (the issue's write_file calls append
a marker then raise). Only the calls after it are known not to have run.
"""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.compaction.stubs import unfinished_outcome
from tests.agent.test_tool_call_incremental_persistence import (
    _attach_real_session_db,
    _durable_messages,
    _make_agent,
    _mock_tool_call,
)


@pytest.fixture(autouse=True)
def _disable_background_titles(monkeypatch):
    monkeypatch.setattr("agent.title_generator.maybe_auto_title", lambda *args, **kwargs: None)


def test_sequential_keyboard_interrupt_keeps_active_effect_unknown(tmp_path):
    agent = _make_agent()
    db_path = tmp_path / "state.db"
    session_id = "sequential-interrupt-effect"
    db = _attach_real_session_db(agent, db_path, session_id)
    marker: list[str] = []

    def interrupt_dispatch(function_name, function_args, effective_task_id, **kwargs):
        marker.append(function_args["path"])
        raise KeyboardInterrupt()

    call_ids = ("a", "b", "c")
    tool_calls = [
        _mock_tool_call(
            name="write_file",
            arguments=json.dumps({"path": str(tmp_path / f"{call_id}.txt"), "content": call_id}),
            call_id=call_id,
        )
        for call_id in call_ids
    ]
    messages = [
        {"role": "user", "content": "write three files"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": call_id, "type": "function",
                 "function": {"name": "write_file", "arguments": json.dumps({"path": str(tmp_path / f"{call_id}.txt")})}}
                for call_id in call_ids
            ],
        },
    ]
    agent._flush_messages_to_session_db(messages)
    assistant_message = SimpleNamespace(content="", tool_calls=tool_calls)

    with (
        patch("tools.calls.handle_function_call", side_effect=interrupt_dispatch),
        patch("agent.tool_executor.maybe_persist_tool_result", side_effect=lambda **kw: kw["content"]),
        pytest.raises(KeyboardInterrupt),
    ):
        agent._execute_tool_calls_sequential(assistant_message, messages, "task-1")
    agent._flush_messages_to_session_db(messages)
    db.close()

    assert marker == [str(tmp_path / "a.txt")]  # a confirmed side effect before the interrupt
    durable = _durable_messages(db_path, session_id)
    tool_rows = [row for row in durable if row.get("role") == "tool"]
    assert [row["tool_call_id"] for row in tool_rows] == list(call_ids)
    by_id = {row["tool_call_id"]: row for row in tool_rows}

    active = by_id["a"]
    assert active.get("effect_disposition") == "unknown"
    assert "already running, so its effects are unknown" in active["content"]
    assert "Check what it changed before repeating it" in active["content"]
    assert unfinished_outcome("write_file", active["content"], active.get("effect_disposition")) == (
        "CANCELLED, effect unknown; check before repeating"
    )
    for call_id in ("b", "c"):
        skipped = by_id[call_id]
        assert skipped.get("effect_disposition") == "none"
        assert "was skipped" in skipped["content"]
        assert unfinished_outcome("write_file", skipped["content"], skipped.get("effect_disposition")) == (
            "CANCELLED, not run"
        )
