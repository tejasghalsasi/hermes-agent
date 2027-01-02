"""#169610: a definitive foreground approval send failure must fail the wait closed, not block for timeout."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import gateway.run as gateway_run
from gateway.platforms.base import SendResult
from gateway.run_turn_runner import TurnRunner
from approval import gate as _approval
from approval import gateway_wait as wait_mod

SESSION = "agent:main:telegram:dm:169610"
APPROVAL = {"command": "rm -rf /tmp/x", "description": "recursive delete", "pattern_key": "k", "request_id": "req-169610"}


class _Fut:
    def __init__(self, result):
        self._r = result

    def result(self, timeout=None):
        return self._r


def _runner(monkeypatch, tmp_path, adapter):
    (tmp_path / "config.yaml").write_text("display: {}\n", encoding="utf-8")
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    monkeypatch.setattr("gateway.platforms.base_exec_approval.approval_timeout_seconds", lambda: 300)
    runner = object.__new__(TurnRunner)
    runner._ctx = SimpleNamespace(
        _status_adapter=adapter, _status_chat_id="C1", _status_thread_metadata=None,
        session_key=SESSION, source=SimpleNamespace(platform=SimpleNamespace(value="telegram")),
    )
    runner._schedule = lambda coro, _label: _Fut(asyncio.run(coro))
    runner._close_native_stream_boundary = lambda _why: None
    return runner


def test_foreground_definitive_approval_send_failure_returns_notify_failed(monkeypatch, tmp_path, caplog):
    class _FloodedAdapter:
        typed_command_prefix = "/"

        def pause_typing_for_chat(self, chat_id):
            return None

        async def send_exec_approval(self, *a, **k):
            return SendResult(success=False, error="flood_control:52.0")

        async def send(self, chat_id, message, **k):
            return SendResult(success=False, error="flood_control:52.0")

    runner = _runner(monkeypatch, tmp_path, _FloodedAdapter())
    with _approval._lock:
        _approval._gateway_queues.clear()
        _approval._gateway_notify_cbs.clear()
    monkeypatch.setattr(wait_mod._ctx, "_fire_approval_hook", lambda name, **kw: None)
    polled = []
    monkeypatch.setattr(wait_mod, "_poll_event", lambda *a, **k: polled.append(1) or {"resolved": False, "choice": None, "reason": None})

    decision = wait_mod._await_gateway_decision(SESSION, runner._approval_notify_sync, dict(APPROVAL))

    assert decision.get("notify_failed") is True, decision
    assert polled == [], "a definitive failed prompt must not enter the approval timeout poll"
    with _approval._lock:
        assert not _approval._gateway_queues.get(SESSION)


def test_ambiguous_text_ack_still_stays_armed(monkeypatch, tmp_path):
    class _AmbiguousAdapter:
        typed_command_prefix = "/"

        def pause_typing_for_chat(self, chat_id):
            return None

        async def send_exec_approval(self, *a, **k):
            return SendResult(success=False, error="Not connected")

        async def send(self, chat_id, message, **k):
            return SendResult(success=True, message_id="m1")

    runner = _runner(monkeypatch, tmp_path, _AmbiguousAdapter())
    outcomes = iter(["failed", "ambiguous"])
    monkeypatch.setattr(gateway_run, "_approval_send_outcome", lambda fut, timeout=15: next(outcomes))

    runner._approval_notify_sync(dict(APPROVAL))  # must not raise for an ambiguous ack
