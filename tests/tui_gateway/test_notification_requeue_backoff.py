"""A poller that re-queues an event it cannot claim must back off per event (#174469).

Every live session runs its own poller over one process-wide completion queue, so a foreign event
is dequeued and re-queued by each poller in turn. The old fixed 0.1s sleep retried it at 10 Hz
from every poller (an O(N^2) retry loop with a store open per ownership check). The requeue delay
now doubles per event up to a cap, resets once this session routes the event, and the per-session
tracking map stays bounded.
"""

import queue
import threading
from types import SimpleNamespace

from tui_gateway import server


def _restore(saved):
    with server._sessions_lock:
        server._sessions.clear()
        server._sessions.update(saved)


def _setup(monkeypatch):
    saved = dict(server._sessions)
    with server._sessions_lock:
        server._sessions.clear()
        server._sessions["owner"] = {"session_key": "owner-key"}
    waits = []
    monkeypatch.setattr(server, "time", SimpleNamespace(sleep=waits.append, time=lambda: 1.0))
    registry = SimpleNamespace(completion_queue=queue.Queue(), is_completion_consumed=lambda _sid: False)
    session = {"session_key": "other-key", "history_lock": threading.RLock(), "running": False}
    return saved, waits, registry, session


def _foreign_event(**extra):
    evt = {"type": "completion", "origin_ui_session_id": "owner", "session_id": "proc-1"}
    evt.update(extra)
    return evt


def test_foreign_requeue_backoff_doubles_and_caps(monkeypatch):
    saved, waits, registry, session = _setup(monkeypatch)
    evt = _foreign_event()
    try:
        for _ in range(8):
            assert server._notif_handle_event("other", session, dict(evt), set(), registry,
                                              lambda _e: "t", None) is True
            assert registry.completion_queue.get_nowait()["session_id"] == "proc-1"
        assert waits == [0.1, 0.2, 0.4, 0.8, 1.6, 2.0, 2.0, 2.0], waits
        assert server._NOTIF_REQUEUE_BACKOFF_MAX_S == 2.0
        assert server._NOTIF_REQUEUE_BACKOFF_MAX_S < server._KANBAN_POLL_SECONDS
    finally:
        _restore(saved)


def test_foreign_requeue_backoff_is_per_event(monkeypatch):
    saved, waits, registry, session = _setup(monkeypatch)
    a = _foreign_event(session_id="proc-a")
    b = _foreign_event(session_id="proc-b")
    try:
        for evt in (a, a, a, b):
            assert server._notif_handle_event("other", session, dict(evt), set(), registry,
                                              lambda _e: "t", None) is True
            registry.completion_queue.get_nowait()
        # a is at its third step (0.4); b starts from the floor even though it shares the session.
        assert waits == [0.1, 0.2, 0.4, 0.1], waits
    finally:
        _restore(saved)


def test_routed_event_forgets_its_retry_delay(monkeypatch):
    """Once this session routes the event (no longer foreign), a later requeue starts at the floor."""
    saved, waits, registry, session = _setup(monkeypatch)
    evt = {"type": "completion", "session_id": "proc-1"}
    try:
        monkeypatch.setattr(server, "_notification_event_belongs_elsewhere", lambda *_a: True)
        for _ in range(3):
            assert server._notif_handle_event("other", session, dict(evt), set(), registry,
                                              lambda _e: "", None) is True
            registry.completion_queue.get_nowait()
        assert waits == [0.1, 0.2, 0.4], waits
        assert len(session["_notif_requeue_delays"]) == 1

        # The owner finished: this session now routes the event (empty render ends the pass).
        monkeypatch.setattr(server, "_notification_event_belongs_elsewhere", lambda *_a: False)
        assert server._notif_handle_event("other", session, dict(evt), set(), registry,
                                          lambda _e: "", None) is True
        assert "_notif_requeue_delays" not in session

        # It comes back from another consumer: the sleep matches the old first-retry floor again.
        waits.clear()
        monkeypatch.setattr(server, "_notification_event_belongs_elsewhere", lambda *_a: True)
        assert server._notif_handle_event("other", session, dict(evt), set(), registry,
                                          lambda _e: "", None) is True
        assert waits == [0.1], waits
    finally:
        _restore(saved)


def test_requeue_tracking_map_is_bounded(monkeypatch):
    saved, waits, registry, session = _setup(monkeypatch)
    try:
        events = [_foreign_event(session_id=f"proc-{i}") for i in range(server._NOTIF_REQUEUE_TRACKED_MAX + 6)]
        for evt in events:
            assert server._notif_handle_event("other", session, evt, set(), registry,
                                              lambda _e: "t", None) is True
            registry.completion_queue.get_nowait()
        delays = session["_notif_requeue_delays"]
        assert len(delays) == server._NOTIF_REQUEUE_TRACKED_MAX
        # The oldest event was dropped, so its next requeue starts over at the floor: no unbounded growth.
        waits.clear()
        assert server._notif_handle_event("other", session, events[0], set(), registry,
                                          lambda _e: "t", None) is True
        assert waits == [0.1], waits
    finally:
        _restore(saved)
