"""/loop ticks are admitted through the internal-event receipt: a restart drain refuses them and
keeps the tick pending for the restarted gateway, and an admitted tick carries the
admitted-before-drain mark so a queued follow-up survives the drain discard.
"""

import asyncio
import time

import pytest

from gateway.platforms.event import MessageEvent
from hermes_cli.goals import manager as goals
from hermes_cli.loops import LoopManager, dispatch_loop_command
from tests.gateway.restart_test_helpers import make_restart_runner, make_restart_source

KEY = "agent:main:telegram:dm:123456"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    (tmp_path / ".hermes").mkdir()
    goals._DB_CACHE.clear()
    goals._get_session_db()
    yield
    goals._DB_CACHE.clear()


async def drain(adapter):
    while adapter._background_tasks:
        await asyncio.gather(*list(adapter._background_tasks), return_exceptions=True)
        await asyncio.sleep(0)


def loop_route(runner, adapter, source):
    key = adapter._event_session_key(MessageEvent(text="", source=source))
    runner._loop_route_source = lambda _route, _profile: (source, key)
    runner._delivery_adapter_for = lambda _source: adapter
    runner._prime_revived_route = lambda *_a: None

    async def authorized(_source, _check=None):
        return True

    runner._authorize_source_prepared = authorized
    events = []

    async def agent_turn(event, source, quick_key, run_generation):
        events.append(event)

    runner._handle_message_with_agent = agent_turn
    adapter.gateway_runner = runner
    adapter.set_message_handler(runner._handle_message)
    return key, events


def due_loop(sid, chat_id, command="1m check CI"):
    mgr = LoopManager(sid)
    dispatch_loop_command(mgr, command, route={"platform": "telegram", "chat_id": chat_id})
    mgr = LoopManager(sid)
    mgr.state.next_due_at = time.time() - 60
    mgr._save()
    return mgr.state


@pytest.mark.asyncio
async def test_loop_tick_during_restart_drain_stays_due_and_runs_after_restart(home):
    runner, adapter = make_restart_runner()
    source = make_restart_source()
    _key, events = loop_route(runner, adapter, source)
    sid = "sid-loop-drain"
    state = due_loop(sid, source.chat_id)
    now = time.time() + 1

    runner._draining = True  # /restart is waiting for other sessions to finish
    await runner._loop_wakeup_fire_one(sid, state, now, set())
    assert events == []
    assert adapter.sent == []  # refused up front: no drain notice for a tick that never ran
    after = LoopManager(sid).state
    assert after.status == "active" and not after.awaiting_response
    assert after.queued_turn == "" and after.ticks_fired == 0
    assert LoopManager(sid).is_due()  # kept pending for the restarted gateway's next scan

    runner._draining = False  # the restarted gateway's watcher retries the tick
    await runner._loop_wakeup_fire_one(sid, LoopManager(sid).state, now, set())
    await drain(adapter)
    assert len(events) == 1 and "check CI" in events[0].text
    admitted = LoopManager(sid).state
    assert admitted.awaiting_response and admitted.ticks_fired == 1
    assert admitted.queued_turn and events[0].metadata["loop_tick_id"] == admitted.queued_turn
    assert events[0]._admitted_before_drain is True


@pytest.mark.asyncio
async def test_slash_loop_tick_during_restart_drain_is_not_completed(home):
    """A slash tick completes at dispatch, but only once it was admitted: a refused drain tick
    must not burn its --times run or dispatch its command."""
    runner, _adapter = make_restart_runner()
    source = make_restart_source()
    spawned = []

    class Adapter:
        gateway_runner = None

        async def handle_message(self, event):
            event._gateway_accepted = True
            spawned.append(event)

    adapter = Adapter()
    adapter.gateway_runner = runner
    key = "agent:main:telegram:dm:123456"
    runner._loop_route_source = lambda _route, _profile: (source, key)
    runner._delivery_adapter_for = lambda _source: adapter
    runner._prime_revived_route = lambda *_a: None

    async def authorized(_source, _check=None):
        return True

    runner._authorize_source_prepared = authorized
    sid = "sid-slash-drain"
    state = due_loop(sid, source.chat_id, command="1m /my-skill check CI --times 1")
    now = time.time() + 1

    runner._draining = True
    await runner._loop_wakeup_fire_one(sid, state, now, set())
    assert spawned == []
    after = LoopManager(sid).state
    assert after.status == "active" and not after.awaiting_response
    assert after.ticks_fired == 0
    assert LoopManager(sid).is_due()

    runner._draining = False
    await runner._loop_wakeup_fire_one(sid, LoopManager(sid).state, now, set())
    assert [e.text for e in spawned] == ["/my-skill check CI"]
    assert spawned[0].metadata["loop_tick_id"] == "" and spawned[0]._admitted_before_drain is True
    finished = LoopManager(sid).state
    assert finished.status == "done" and finished.ticks_fired == 1


@pytest.mark.asyncio
async def test_loop_tick_admitted_before_drain_survives_the_pending_discard(home):
    runner, adapter = make_restart_runner()
    source = make_restart_source()
    key, events = loop_route(runner, adapter, source)
    sid = "sid-loop-mark"
    state = due_loop(sid, source.chat_id)
    adapter._active_sessions[key] = asyncio.Event()  # a turn is still running in this chat

    await runner._loop_wakeup_fire_one(sid, state, state.next_due_at + 1, set())
    assert events == []  # queued behind the running turn, not started
    pending = adapter._pending_messages[key]
    token = LoopManager(sid).state.queued_turn
    assert pending.internal is True and pending._admitted_before_drain is True
    assert pending.metadata["loop_tick_id"] == token

    runner._draining = True
    event, text = await runner._run_agent_drain_pending(
        {"final_response": "done"}, adapter, source, key
    )
    assert event is pending and "check CI" in text  # runs next instead of being discarded
