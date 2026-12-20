"""Handing a subagent's background process to its parent emits a parent-scoped ``process.handoff`` event.

The desktop status stack refreshes on this frame instead of waiting for ``subagent.complete``.
"""

from __future__ import annotations

from terminal_backends.process_registry import ProcessSession, process_registry


def test_tui_gateway_wires_handoff_event_on_the_parent_session(monkeypatch):
    from tui_gateway import server

    frames = []
    monkeypatch.setattr(server, "_sessions", {
        "sid-parent": {"session_key": "parent-session-key"},
        "sid-child": {"session_key": "sa-child-session-key"},
    })
    monkeypatch.setattr(server, "write_json", lambda frame: frames.append(frame) or True)
    monkeypatch.setattr(server, "_desktop_ui_wired", True)
    for attr in ("on_output", "on_close", "on_handoff"):
        monkeypatch.setattr(process_registry, attr, None, raising=False)

    server._wire_desktop_sinks()
    session = ProcessSession(
        id="proc_handofftui", command="sleep 30", task_id="child-container",
        owner_task_id="sa-child", session_key="sa-child-session-key",
    )
    process_registry._running[session.id] = session
    try:
        assert process_registry.transfer_ownership(
            session.id, from_owner="sa-child", to_owner="parent-turn-1", to_task_id="parent-container",
            to_session_key="parent-session-key", note="watch CI",
        ) is session
    finally:
        process_registry._running.pop(session.id, None)

    assert len(frames) == 1
    params = frames[0]["params"]
    assert params["type"] == "process.handoff"
    assert params["session_id"] == "sid-parent"
    assert params["payload"] == {"process_id": session.id}


def test_tui_gateway_handoff_event_is_dropped_without_a_live_parent_session(monkeypatch):
    from tui_gateway import server

    frames = []
    monkeypatch.setattr(server, "_sessions", {"sid-child": {"session_key": "sa-child-session-key"}})
    monkeypatch.setattr(server, "write_json", lambda frame: frames.append(frame) or True)
    monkeypatch.setattr(server, "_desktop_ui_wired", True)
    for attr in ("on_output", "on_close", "on_handoff"):
        monkeypatch.setattr(process_registry, attr, None, raising=False)

    server._wire_desktop_sinks()
    session = ProcessSession(
        id="proc_handofforphan", command="sleep 30", owner_task_id="sa-child",
        session_key="sa-child-session-key",
    )
    process_registry._running[session.id] = session
    try:
        assert process_registry.transfer_ownership(
            session.id, from_owner="sa-child", to_owner="parent-turn-1", to_task_id="parent-container",
            to_session_key="parent-session-key", note="watch CI",
        ) is session
    finally:
        process_registry._running.pop(session.id, None)

    # Never an unscoped frame: Desktop would attribute it to whichever chat happens to be active.
    assert frames == []
