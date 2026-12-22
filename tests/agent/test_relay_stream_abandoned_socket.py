"""An abandoned Relay provider stream must unblock its reader thread (#174256).

``ManagedLlmStream._provider_stream`` reads each provider chunk through ``asyncio.to_thread``.
asyncio cannot interrupt a thread blocked in a C-level ``ssl.read``, so an attempt that errors or
is closed mid-read leaves the borrowed worker parked on the connection's socket -- one core
pinned at 100% for hours, no log line. The stream's finally block now shuts the attempt's socket
down (``shutdown(SHUT_RDWR)``, FD-safe from any thread) so the reader returns to the pool.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
from types import SimpleNamespace

from agent import relay_llm


class _Response:
    """Just the surface ``_socket_from_response`` walks: extensions["network_stream"]._sock."""

    def __init__(self, sock):
        self.extensions = {"network_stream": SimpleNamespace(_sock=sock)}
        self.stream = None


class _BlockingProviderStream:
    """A provider stream whose first chunk read parks on a socket like a blocking ssl.read."""

    def __init__(self, sock, unblocked):
        self.response = _Response(sock)
        self._sock = sock
        self._unblocked = unblocked
        self.started = threading.Event()
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        self.started.set()
        try:
            self._sock.recv(1)
        except OSError:
            pass
        self._unblocked.set()
        raise StopIteration

    def close(self):
        self.closed = True


class _FiniteProviderStream:
    def __init__(self, sock, chunks):
        self.response = _Response(sock)
        self._chunks = chunks
        self.closed = False

    def __iter__(self):
        return iter(self._chunks)

    def close(self):
        self.closed = True


class _Attempt:
    """The _ManagedAttempt hooks _provider_stream uses, without a Relay runtime."""

    def callback_stack(self):
        return None

    def run_callback(self, callback, *args, scope_stack=None):
        return callback(*args)

    def provider_request(self, next_request):
        return next_request


def _bare_stream(factory):
    stream = object.__new__(relay_llm.ManagedLlmStream)
    stream._stream_factory = factory
    stream._on_stream_created = None
    stream._completed_response_predicate = None
    stream._accept_chunk = None
    stream._raw_chunks = []
    stream.final_response = None
    stream._provider_completed = False
    stream._callback_error = None
    stream._close_error = None
    return stream


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_abandoned_provider_read_wakes_the_blocked_reader_thread():
    reader, writer = socket.socketpair()
    reader.settimeout(6.0)  # a base-code failure must not leave the pool thread stuck at exit
    unblocked = threading.Event()
    raw = _BlockingProviderStream(reader, unblocked)
    stream = _bare_stream(lambda _request: raw)
    try:
        async def abandon():
            chunks = stream._provider_stream(_Attempt(), None)
            pending = asyncio.ensure_future(chunks.__anext__())
            # Wait until the worker thread is parked in recv, then abandon the read.
            entered = await asyncio.get_running_loop().run_in_executor(None, raw.started.wait, 5.0)
            assert entered, "the provider reader never started"
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pending
            await chunks.aclose()

        _run(abandon())
        assert unblocked.wait(1.5), "the abandoned reader thread stayed parked on its socket"
        assert raw.closed
    finally:
        reader.close()
        writer.close()


def test_clean_provider_stream_exhaustion_leaves_the_socket_alone():
    reader, writer = socket.socketpair()
    raw = _FiniteProviderStream(reader, [{"delta": "hi"}])
    stream = _bare_stream(lambda _request: raw)
    try:
        async def drain():
            return [chunk async for chunk in stream._provider_stream(_Attempt(), None)]

        assert _run(drain()) == [{"delta": "hi"}]
        assert raw.closed
        # The worker thread returned on its own after a normal exhaustion: nothing shut the
        # connection down, so a pooled keep-alive socket is not killed under a clean stream.
        writer.settimeout(0.2)
        try:
            writer.recv(1)
        except TimeoutError:
            pass
        else:
            raise AssertionError("a clean stream exhaustion shut down its provider socket")
    finally:
        reader.close()
        writer.close()


def test_provider_socket_shutdown_helper_tolerates_a_shapeless_stream():
    relay_llm._shutdown_provider_reader_socket(None)
    relay_llm._shutdown_provider_reader_socket(SimpleNamespace())
    relay_llm._shutdown_provider_reader_socket(SimpleNamespace(response=SimpleNamespace()))
