"""A stalled secondary WebSocket send must not hold WsPublisherTransport.close() past the
worker join grace period (#181622)."""
import contextlib
import queue
import threading

import pytest

from tests.waiting import wait_until
from tui_gateway import event_publisher
from tui_gateway.transport import TeeTransport


class _StalledSocket:
    def __init__(self):
        self.sent = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
        self.close_calls = 0

    def send(self, _data):
        self.sent.set()
        self.release.wait(10)

    def close(self):
        self.close_calls += 1
        self.closed.set()


class _Primary:
    def write(self, _obj):
        return True

    def close(self):
        pass


def _publisher(monkeypatch):
    sock = _StalledSocket()
    monkeypatch.setattr(event_publisher, "ws_connect", lambda *_a, **_k: sock)
    return event_publisher.WsPublisherTransport("ws://127.0.0.1:9119/api/pub"), sock


def _stop_enqueued(publisher):
    with publisher._q.mutex:
        return any(item is event_publisher._DRAIN_STOP for item in publisher._q.queue)


@pytest.mark.parametrize("via_tee", [False, True], ids=["publisher", "tee"])
def test_close_returns_while_secondary_send_is_stalled(monkeypatch, via_tee):
    publisher, sock = _publisher(monkeypatch)
    worker = publisher._worker
    closer = None
    try:
        assert publisher.write({"event": "one"}) is True
        assert sock.sent.wait(2), "worker never entered the stalled send"
        close = (lambda: TeeTransport(_Primary(), publisher).close()) if via_tee else publisher.close
        closer = threading.Thread(target=close, name="test-publisher-close")
        closer.start()
        wait_until(lambda: _stop_enqueued(publisher), timeout=2, what="stop sentinel enqueued")

        closer.join(3.35)
        assert not closer.is_alive(), "close stayed blocked on the stalled secondary send"
        assert sock.closed.wait(1), "close did not close the stalled socket after the grace"
        assert sock.close_calls == 1
        assert publisher._dead is True and publisher._ws is None
        assert worker is not None and worker.is_alive(), "the stalled send should still be held"
    finally:
        sock.release.set()
        if closer is not None:
            closer.join(2)
        if worker is not None:
            worker.join(2)


def test_close_remains_bounded_when_queue_is_full_and_send_stalled(monkeypatch):
    publisher, sock = _publisher(monkeypatch)
    worker = publisher._worker
    closer = None
    try:
        assert publisher.write({"event": "one"}) is True
        assert sock.sent.wait(2), "worker never entered the stalled send"
        while publisher.write({"event": "queued"}):
            pass  # fill all _QUEUE_MAX slots; best-effort close cannot enqueue the sentinel
        assert not _stop_enqueued(publisher)
        closer = threading.Thread(target=publisher.close, name="test-full-queue-close")
        closer.start()
        closer.join(3.35)
        assert not closer.is_alive(), "full-queue close blocked on the stalled send"
        assert sock.closed.wait(1) and sock.close_calls == 1
    finally:
        sock.release.set()
        if closer is not None:
            closer.join(2)
        if worker is not None:
            wait_until(lambda: publisher._q.empty(), timeout=2, what="worker draining the queue")
            with contextlib.suppress(queue.Full):
                publisher._q.put_nowait(event_publisher._DRAIN_STOP)
            worker.join(2)
