"""A platform fronted by the relay adapter still receives kanban notifications.

Issue #180906: on a gateway that runs only the ``relay`` adapter, fronting another
platform (``GATEWAY_RELAY_PLATFORMS=discord``), a subscription stored under the
fronted platform was never claimed. The collector's coarse ``active_platforms``
pre-filter and ``_adapter_for_subscription`` both looked only at native adapters,
so the subscription was skipped every tick with a DEBUG line. Delivery must
resolve the logical platform through the same rule as
``gateway.delivery.resolve_delivery_transport`` (a native adapter wins; Relay is
eligible only when it advertises ``fronts_platform``) and send through the
relay's ``send_for_platform`` so the connector sees the logical platform.
"""

import asyncio
from types import SimpleNamespace

from gateway.config import Platform
from gateway.run import GatewayRunner
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_notify as kbn


class RelayRecordingAdapter:
    def __init__(self, fronted=()):
        self.fronted = {str(getattr(p, "value", p)) for p in fronted}
        self.sent = []
        self.platform_sent = []

    def fronts_platform(self, platform):
        return str(getattr(platform, "value", platform)) in self.fronted

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text, "metadata": metadata or {}})

    async def send_for_platform(self, logical_platform, chat_id, content, metadata=None):
        self.platform_sent.append((str(getattr(logical_platform, "value", logical_platform)), chat_id, content))

    def extract_local_files(self, text):
        return [], ""


class NativeRecordingAdapter:
    def __init__(self):
        self.sent = []

    async def send(self, chat_id, text, metadata=None):
        self.sent.append({"chat_id": chat_id, "text": text, "metadata": metadata or {}})

    def extract_local_files(self, text):
        return [], ""


def _make_runner(adapters):
    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = adapters
    runner._kanban_sub_fail_counts = {}
    runner._kanban_dispatcher_lock_handle = object()
    runner.config = SimpleNamespace(platforms={}, multiplex_profiles=False)
    return runner


async def _run_one_notifier_tick(monkeypatch, runner):
    real_sleep = asyncio.sleep

    async def fake_sleep(delay):
        if delay == 5:
            return
        runner._running = False
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    await runner._kanban_notifier_watcher(interval=1)


def _completed_task_with_sub(tmp_path, monkeypatch, platform="discord", chat_id="chat-1"):
    db_path = tmp_path / "board.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    kb.init_db()
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="relay fronted", assignee="worker")
        kbn.add_notify_sub(conn, task_id=tid, platform=platform, chat_id=chat_id)
        kb.complete_task(conn, tid, summary="done")
        return tid
    finally:
        conn.close()


def test_relay_fronted_subscription_is_claimed_and_delivered(tmp_path, monkeypatch):
    _completed_task_with_sub(tmp_path, monkeypatch)
    relay = RelayRecordingAdapter(fronted=[Platform.DISCORD])
    runner = _make_runner({Platform.RELAY: relay})

    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(relay.platform_sent) == 1
    logical, chat_id, _content = relay.platform_sent[0]
    assert (logical, chat_id) == ("discord", "chat-1")
    assert relay.sent == []


def test_relay_that_does_not_front_the_platform_still_skips(tmp_path, monkeypatch):
    _completed_task_with_sub(tmp_path, monkeypatch)
    relay = RelayRecordingAdapter(fronted=[Platform.SLACK])
    runner = _make_runner({Platform.RELAY: relay})

    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert relay.platform_sent == []
    assert relay.sent == []


def test_native_adapter_wins_over_relay(tmp_path, monkeypatch):
    _completed_task_with_sub(tmp_path, monkeypatch)
    native = NativeRecordingAdapter()
    relay = RelayRecordingAdapter(fronted=[Platform.DISCORD])
    runner = _make_runner({Platform.DISCORD: native, Platform.RELAY: relay})

    asyncio.run(_run_one_notifier_tick(monkeypatch, runner))

    assert len(native.sent) == 1
    assert relay.platform_sent == []
    assert relay.sent == []
