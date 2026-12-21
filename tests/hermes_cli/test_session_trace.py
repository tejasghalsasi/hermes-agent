"""Read-only event-level session trace: CLI output, lineages, and no store writes."""

from __future__ import annotations

import json
import sys

from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_seed import seed_messages, seed_session


def _run_cli(monkeypatch, argv_tail):
    import hermes_cli.main as main_mod

    monkeypatch.setattr(sys, "argv", ["hermes", "sessions", *argv_tail])
    try:
        main_mod.main()
    except SystemExit as exc:
        return exc.code or 0
    return 0


def test_trace_cli_emits_ordered_events_and_preserves_store(tmp_path, monkeypatch, capsys):
    home = tmp_path
    monkeypatch.setenv("HERMES_HOME", str(home))
    path = home / "state.db"
    with open_persistence(profile_scope(home=home)) as db:
        seed_session(db, "trace-1", "cli", title="Trace fixture")
        seed_messages(
            db, "trace-1",
            {"role": "user", "content": "Inspect the repo", "timestamp": 10},
            {"role": "user", "content": "[IMPORTANT: Background process 1 completed]",
             "display_kind": "hidden", "timestamp": 10.5},
            {"role": "assistant", "content": "Working on it", "timestamp": 11, "tool_calls": [
                {"id": "call-1", "type": "function",
                 "function": {"name": "terminal", "arguments": json.dumps({"command": "ls -la"})}}]},
            {"role": "tool", "content": json.dumps({"output": "README.md", "exit_code": 0}),
             "tool_call_id": "call-1", "tool_name": "terminal", "timestamp": 12},
            {"role": "assistant", "content": "Done", "finish_reason": "stop", "timestamp": 13},
            {"role": "user", "content": "Now delegate", "timestamp": 14},
            {"role": "assistant", "content": "", "timestamp": 15, "tool_calls": [
                {"id": "call-2", "type": "function",
                 "function": {"name": "delegate_task", "arguments": json.dumps({
                     "tasks": [{"goal": "Research A", "context": "ctx A"},
                               {"goal": "Research B", "group": "g1"}]})}}]},
            {"role": "tool", "content": json.dumps({"error": "delegation backend missing"}),
             "tool_call_id": "call-2", "tool_name": "delegate_task", "timestamp": 16},
            {"role": "assistant", "content": "", "finish_reason": "error", "timestamp": 17},
        )
    before = path.read_bytes()

    assert _run_cli(monkeypatch, ["trace", "trace-1"]) == 0
    captured = capsys.readouterr().out
    assert path.read_bytes() == before

    lines = [json.loads(line) for line in captured.splitlines()]
    header, *events = lines
    assert header["type"] == "session"
    assert header["id"] == "trace-1"
    assert header["title"] == "Trace fixture"
    assert header["segments"] == ["trace-1"]
    assert header["event_count"] == len(events) == 12
    assert header["event_counts"] == {
        "turn": 4, "tool_call": 2, "tool_result": 2,
        "subagent_spawn": 2, "compression": 0, "error": 2,
    }
    assert [event["seq"] for event in events] == list(range(len(events)))
    assert [event["type"] for event in events] == [
        "turn", "turn", "tool_call", "tool_result", "turn", "turn",
        "tool_call", "subagent_spawn", "subagent_spawn", "tool_result", "error", "error",
    ]
    timestamps = [event["timestamp"] for event in events]
    assert timestamps == sorted(timestamps)
    assert [(event["role"], event["turn"]) for event in events if event["type"] == "turn"] == [
        ("user", 1), ("assistant", 1), ("assistant", 1), ("user", 2),
    ]
    assert events[2]["tool"] == "terminal" and events[2]["call_id"] == "call-1"
    assert events[2]["arguments_preview"] == '{"command": "ls -la"}'
    assert events[2]["argument_keys"] == ["command"]
    assert events[3]["ok"] is True and events[3]["preview"] == "README.md"
    spawns = [event for event in events if event["type"] == "subagent_spawn"]
    assert [(spawn["task_index"], spawn["goal_preview"]) for spawn in spawns] == [
        (0, "Research A"), (1, "Research B"),
    ]
    assert spawns[1]["group"] == "g1"
    assert events[9]["ok"] is False and events[9]["error"] == "delegation backend missing"
    assert events[10]["source"] == "tool" and events[10]["tool"] == "delegate_task"
    assert events[11]["source"] == "assistant" and events[11]["finish_reason"] == "error"

    assert _run_cli(monkeypatch, ["trace", "trace-1", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["version"] == 1
    assert doc["session"]["id"] == "trace-1"
    assert doc["events"] == events
    assert doc["event_counts"] == header["event_counts"]
    assert doc["delegates"] == []


def test_trace_follows_compression_lineage_and_dedupes_carried_tail(tmp_path, monkeypatch, capsys):
    from persistence import SessionId
    from persistence.conversation.lineage import CompressionChild
    from persistence.conversation.messages import NewMessage

    home = tmp_path
    monkeypatch.setenv("HERMES_HOME", str(home))
    a = [
        {"role": "user", "content": "A", "timestamp": 10, "message_uid": "ask-A"},
        {"role": "assistant", "content": "reply A", "timestamp": 11, "message_uid": "reply-A"},
    ]
    b = [
        {"role": "user", "content": "B", "timestamp": 20, "message_uid": "ask-B"},
        {"role": "assistant", "content": "reply B", "timestamp": 21, "message_uid": "reply-B"},
    ]
    with open_persistence(profile_scope(home=home)) as db:
        seed_session(db, "trace-root", "cli")
        seed_messages(db, "trace-root", *a)
        handoff = [
            {"role": "user", "content": "summary of A", "_compressed_summary": True,
             "timestamp": 12, "message_uid": "summary-1"},
            *a,
        ]
        db.lineage.publish_compression_child(
            "trace-root", CompressionChild(session_id=SessionId("trace-tip"), source="cli"),
            [NewMessage.from_live(message) for message in handoff],
            require_compression_lease=False,
        )
        seed_messages(db, "trace-tip", *b)
        seed_session(db, "trace-child", "tool", parent_session_id="trace-tip",
                     model_config={"_delegate_from": "trace-tip"})
        seed_messages(db, "trace-child", {"role": "user", "content": "child goal", "timestamp": 30})

    assert _run_cli(monkeypatch, ["trace", "trace-root"]) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    header, *events = lines
    assert header["id"] == "trace-root"
    assert header["tip_id"] == "trace-tip"
    assert header["segments"] == ["trace-root", "trace-tip"]
    assert [delegate["id"] for delegate in header["delegates"]] == ["trace-child"]
    assert [event["type"] for event in events] == [
        "turn", "turn", "compression", "compression", "turn", "turn",
    ]
    continuation = next(
        event for event in events
        if event["type"] == "compression" and event["detail"] == "continuation"
    )
    assert (continuation["from_session_id"], continuation["to_session_id"]) == ("trace-root", "trace-tip")
    summary = next(
        event for event in events
        if event["type"] == "compression" and event["detail"] == "summary"
    )
    assert summary["preview"] == "summary of A"
    assert [event["preview"] for event in events if event["type"] == "turn"] == [
        "A", "reply A", "B", "reply B",
    ]
    assert header["event_counts"]["turn"] == 4

    # Querying the tip (or a prefix) traces the same lineage.
    assert _run_cli(monkeypatch, ["trace", "trace-tip", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["session"]["segments"] == ["trace-root", "trace-tip"]
    assert [event["type"] for event in doc["events"]] == [event["type"] for event in events]


def test_trace_unknown_session_exits_nonzero_and_prefix_resolves(tmp_path, monkeypatch, capsys):
    home = tmp_path
    monkeypatch.setenv("HERMES_HOME", str(home))
    with open_persistence(profile_scope(home=home)) as db:
        seed_session(db, "session-abc", "cli")
        seed_messages(db, "session-abc", {"role": "user", "content": "hello", "timestamp": 1})

    assert _run_cli(monkeypatch, ["trace", "does-not-exist"]) == 1
    assert "No session 'does-not-exist'" in capsys.readouterr().out

    assert _run_cli(monkeypatch, ["trace", "session-a"]) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["type"] == "session" and lines[0]["id"] == "session-abc"
