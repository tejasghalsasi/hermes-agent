"""The static fallback's Completed Actions keeps each tool outcome with the call line that made it (#181219).

Twelve assistant rows used to fill the Completed Actions slice before the first tool outcome, so a refused
terminal call and a successful one produced byte-identical handoffs that both said only
``Called tool(s): terminal``.
"""

from __future__ import annotations

import json

from agent.compaction.context_compressor import ContextCompressor


def _compressor() -> ContextCompressor:
    return ContextCompressor(model="gpt-4o", config_context_length=131072, quiet_mode=True)


def _call(call_id: str, name: str, arguments: dict) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def _terminal_rows(executed: bool, replies: int) -> list[dict]:
    """The reporter's fixture: one terminal call, then ``replies`` ordinary user/assistant exchanges."""
    call = _call("c1", "terminal", {"command": "rebuild-index"})
    rows = [
        {"role": "user", "content": "Check index"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps(
            {"executed": executed, "output": "complete" if executed else "approval declined",
             "exit_code": 0 if executed else None})},
    ]
    for i in range(replies):
        rows += [{"role": "user", "content": f"Check {i}"}, {"role": "assistant", "content": f"Checked {i}"}]
    return rows


def test_static_fallback_distinguishes_refused_and_executed_call_past_twelve_actions():
    compressor = _compressor()
    for replies in (10, 11, 20):
        refused = compressor._build_static_fallback_summary(_terminal_rows(False, replies))
        executed = compressor._build_static_fallback_summary(_terminal_rows(True, replies))
        assert refused != executed, f"refused and executed handoffs identical at {replies} replies"
        assert "did not run" in refused
        assert "exit 0" in executed


def test_completed_actions_never_shows_a_call_line_whose_outcome_was_cut():
    """The budget is spent on whole entries: the call line and its outcome drop together, never the verdict alone."""
    rows: list[dict] = [{"role": "user", "content": "go"}]
    for i in range(11):
        rows += [{"role": "user", "content": f"step {i}"}, {"role": "assistant", "content": f"Checked {i}"}]
    rows += [
        {"role": "assistant", "content": "", "tool_calls": [_call("c1", "terminal", {"command": "make"})]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"output": "boom", "exit_code": 2})},
    ]
    completed = _compressor()._fallback_anchors(rows)["completed"]
    assert len(completed) == 11
    assert not any("Called tool(s)" in line for line in completed)
    assert not any("exit 2" in line for line in completed)


def test_completed_actions_keeps_the_outcome_next_to_the_call_it_answers():
    """An outcome follows its own call line; ids reused across turns must not move it to a later call."""
    rows: list[dict] = []
    for name, arguments, content in (
        ("read_file", {"path": "a.txt"}, "alpha"),
        ("terminal", {"command": "make"}, json.dumps({"output": "ok", "exit_code": 0})),
    ):
        rows += [
            {"role": "assistant", "content": "", "tool_calls": [_call("call_0", name, arguments)]},
            {"role": "tool", "tool_call_id": "call_0", "content": content},
        ]
    completed = _compressor()._fallback_anchors(rows)["completed"]
    assert len(completed) <= 12
    assert [line.split(". ", 1)[1].split(" ", 2)[0] for line in completed] == [
        "Called", "[read_file]", "Called", "[terminal]"]
    assert "a.txt" in completed[1] and "`make`" in completed[3]
