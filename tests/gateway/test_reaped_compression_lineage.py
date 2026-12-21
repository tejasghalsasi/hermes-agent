"""#172021: rotating compression ends the routed parent with ``compression`` and repoints the
running agent at an open continuation before the gateway route adopts the child. A slash command
arriving in that window must not mistake the compression-ended parent for a reaped session and
interrupt the live turn. Genuinely ended rows and non-compression end reasons stay reapable."""

import asyncio
import os
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.event import MessageEvent, MessageType
from gateway.run import GatewayRunner, _INTERRUPT_REASON_EVICTED
from gateway.run_inbound_reaped import reaped_session_id
from gateway.session import SessionSource, SessionStore
from persistence.conversation.sessions import NewSession, SessionLineageKind


class _Agent:
    def __init__(self, session_id):
        self.session_id = session_id
        self.interrupts = []

    def interrupt(self, text):
        self.interrupts.append(text)

    def get_activity_summary(self):
        return {
            "seconds_since_activity": 0,
            "last_activity_desc": "tool",
            "api_call_count": 1,
            "max_iterations": 50,
        }


class _FakeAdapter:
    def __init__(self):
        self._pending_messages = {}
        self._active_sessions = {}

    async def send(self, *args, **kwargs):
        pass

    def _event_session_key(self, event):
        return f"fake:{event.source.chat_id}"

    def _discard_text_debounce(self, _key):
        pass


class _Runner(GatewayRunner):
    persistence = None


def _make_runner(store) -> GatewayRunner:
    runner = object.__new__(_Runner)
    runner.config = GatewayConfig(
        platforms={Platform.TELEGRAM: PlatformConfig(enabled=True, token="x")}
    )
    runner.adapters = {Platform.TELEGRAM: _FakeAdapter()}
    runner._pending_messages = {}
    runner._voice_mode = {}
    runner._background_tasks = set()
    runner._draining = False
    runner._restart_requested = False
    runner._restart_task_started = False
    runner._restart_detached = False
    runner._restart_via_service = False
    runner._restart_drain_timeout = 0.0
    runner._stop_task = None
    runner._exit_code = None
    runner._update_runtime_status = MagicMock()
    runner._is_user_authorized = lambda _source: True
    runner.hooks = MagicMock()
    runner.hooks.emit = AsyncMock()
    runner.session_store = store
    runner.delivery_router = MagicMock()
    runner._session_db = MagicMock()
    runner.persistence = MagicMock()
    runner.persistence.aio.sessions.get_title = AsyncMock(return_value=None)
    runner.persistence.aio.usage.recent_route = AsyncMock(return_value=None)
    runner.persistence.aio.sessions.get = AsyncMock(return_value=None)
    runner._reasoning_config = None
    runner._provider_routing = {}
    runner._fallback_model = None
    runner._agent_cache = {}
    runner._agent_cache_lock = MagicMock()
    runner._show_reasoning = False
    runner._set_session_env = lambda _context: None
    runner._should_send_voice_reply = lambda *_args, **_kwargs: False
    runner._send_voice_reply = AsyncMock()
    runner._emit_gateway_run_progress = AsyncMock()
    return runner


def _source(chat_id="555001") -> SessionSource:
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id=chat_id,
        chat_type="dm",
        user_id=chat_id,
    )


def _store(tmp_path) -> SessionStore:
    return SessionStore(sessions_dir=tmp_path, config=GatewayConfig())


def _occupy_turn_slot(runner, key, agent):
    state = runner._session_state(key)
    state.turn.agent = agent
    state.turn.started_ts = time.time() - 120


def _setup(tmp_path, chat):
    store = _store(tmp_path)
    src = _source(chat)
    entry = store.get_or_create_session(src)
    return store, src, entry.session_id, store._generate_session_key(src)


def _child(store, sid, parent, key, *, ended=None, lineage_kind=SessionLineageKind.NONE):
    store.persistence.sessions.create(NewSession(
        session_id=sid, source="telegram", parent_session_id=parent,
        session_key=key, lineage_kind=lineage_kind,
    ))
    if ended:
        store.persistence.sessions.end(sid, ended)


def _lineage(store, key, parent, *children, last_ended=None):
    """parent -> c1 -> ...; every parent ends with compression, last stays open unless ``last_ended``."""
    store.persistence.sessions.end(parent, "compression")
    prev = parent
    for i, sid in enumerate(children):
        last = i == len(children) - 1
        _child(store, sid, prev, key, ended=(last_ended if last else "compression"))
        prev = sid


def _build_rotation_agent(db, session_id):
    """Real AIAgent wired to the same store with a deterministic rotating compressor fixture."""
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}):
        from run_agent import AIAgent
        agent = AIAgent(
            api_key="test-key",
            base_url="https://openrouter.ai/api/v1",
            model="test/model",
            quiet_mode=True,
            persistence=db,
            session_id=session_id,
            skip_context_files=True,
            skip_memory=True,
        )
    compressor = MagicMock()
    compressor.compress.return_value = [
        {"role": "user", "content": "[CONTEXT COMPACTION] summary"},
        {"role": "user", "content": "tail"},
    ]
    compressor.compression_count = 1
    compressor.last_prompt_tokens = 0
    compressor.last_completion_tokens = 0
    compressor._last_summary_error = None
    compressor._last_compress_aborted = False
    compressor._last_aux_model_failure_model = None
    compressor._last_aux_model_failure_error = None
    agent.context_compressor = compressor
    agent._compression_feasibility_checked = True
    agent.compression_in_place = False
    return agent


async def _send(runner, src, text):
    cold = AsyncMock(return_value="COLD")
    with (
        patch.object(GatewayRunner, "_handle_message_with_agent", cold),
        patch.object(GatewayRunner, "_run_post_turn_hooks", AsyncMock()),
        patch.object(GatewayRunner, "_clear_durable_active_turn", AsyncMock()),
        patch.object(GatewayRunner, "_persist_active_agents", lambda self: None),
        patch.object(GatewayRunner, "_handle_status_command", AsyncMock(return_value="STATUS")),
        patch.object(GatewayRunner, "_handle_context_command", AsyncMock(return_value="CONTEXT")),
        patch.object(GatewayRunner, "_slash_access_reply", AsyncMock(return_value=None)),
        patch.object(GatewayRunner, "_dispatch_busy_slash_command", AsyncMock(return_value="DISPATCH")),
    ):
        return await runner._handle_message(MessageEvent(
            text=text, message_type=MessageType.TEXT, source=src,
        )), cold


@pytest.mark.asyncio
@pytest.mark.parametrize("hops", [1, 2, 3])
@pytest.mark.parametrize("cmd,expected", [("/status", "STATUS"), ("/context", "CONTEXT")])
async def test_status_after_rotation_keeps_live_turn(tmp_path, hops, cmd, expected):
    store, src, parent, key = _setup(tmp_path, f"c{hops}{cmd[1:]}")
    kids = [f"{parent}_k{i}" for i in range(hops)]
    _lineage(store, key, parent, *kids)
    runner = _make_runner(store)
    agent = _Agent(kids[-1])
    _occupy_turn_slot(runner, key, agent)
    generation = runner._current_session_run_generation(key)

    result, cold = await _send(runner, src, cmd)

    assert result == expected
    assert cold.await_count == 0
    assert agent.interrupts == []
    assert runner._peek_session_state(key).turn.agent is agent
    assert runner._current_session_run_generation(key) == generation


@pytest.mark.asyncio
@pytest.mark.parametrize("cmd", ["/status", "/context", "/help", "/usage", "/model"])
async def test_other_slash_commands_after_rotation_keep_live_turn(tmp_path, cmd):
    store, src, parent, key = _setup(tmp_path, f"cmd{cmd[1:]}")
    child = f"{parent}_child"
    _lineage(store, key, parent, child)
    runner = _make_runner(store)
    agent = _Agent(child)
    _occupy_turn_slot(runner, key, agent)
    generation = runner._current_session_run_generation(key)

    _result, cold = await _send(runner, src, cmd)

    assert cold.await_count == 0
    assert agent.interrupts == []
    assert runner._peek_session_state(key).turn.agent is agent
    assert runner._current_session_run_generation(key) == generation


@pytest.mark.asyncio
async def test_real_rotation_then_status_keeps_live_turn(tmp_path):
    """Drive the real non-in-place ``AIAgent._compress_context`` rotation while a turn is held,
    then inject /status through gateway ingress: the routed parent is compression-ended and the
    live agent is on its open child, which must not be evicted/interrupted (#172021)."""
    store, src, parent, key = _setup(tmp_path, "realrot")
    db = store.persistence
    agent = _build_rotation_agent(db, parent)
    runner = _make_runner(store)
    _occupy_turn_slot(runner, key, agent)
    generation = runner._current_session_run_generation(key)

    messages = [{"role": "user", "content": f"m{i}"} for i in range(20)]
    await asyncio.to_thread(agent._compress_context, messages, "sys", approx_tokens=120_000)

    child = agent.session_id
    assert child != parent
    parent_row, child_row = db.sessions.get(parent), db.sessions.get(child)
    assert parent_row.end_reason == "compression"
    assert child_row.parent_session_id == parent and child_row.end_reason is None
    assert store.peek_session_id(key) == parent  # route not adopted until the turn returns

    result, cold = await _send(runner, src, "/status")

    assert result == "STATUS"
    assert cold.await_count == 0
    assert runner._peek_session_state(key).turn.agent is agent
    assert runner._current_session_run_generation(key) == generation
    assert agent.session_id == child


@pytest.mark.asyncio
async def test_real_status_handler_after_rotation_reports_agent_running(tmp_path):
    """The real /status handler runs after rotation (route heals to the child) and still finds
    the original live agent in the turn slot."""
    store, src, parent, key = _setup(tmp_path, "realstatus")
    _lineage(store, key, parent, f"{parent}_child")
    runner = _make_runner(store)
    agent = _Agent(f"{parent}_child")
    _occupy_turn_slot(runner, key, agent)
    generation = runner._current_session_run_generation(key)

    with (
        patch.object(GatewayRunner, "_persist_active_agents", lambda self: None),
        patch.object(GatewayRunner, "_status_wait_lines", lambda self, _sid: []),
    ):
        result = await runner._handle_message(MessageEvent(
            text="/status", message_type=MessageType.TEXT, source=src,
        ))

    assert isinstance(result, str) and "Agent Running" in result
    assert runner._peek_session_state(key).turn.agent is agent
    assert runner._current_session_run_generation(key) == generation


@pytest.mark.asyncio
async def test_publish_window_with_lease_keeps_live_turn(tmp_path):
    """Between the atomic publish and the agent's session_id swap the parent is still the agent's
    id; the held compression lease + open continuation identify the same rotation window."""
    store, src, parent, key = _setup(tmp_path, "publish")
    _child(store, f"{parent}_child", parent, key)
    store.persistence.sessions.end(parent, "compression")
    assert store.persistence.coordination.try_acquire_compression_lock(
        session_id=parent, holder="compressor", ttl_seconds=60)
    runner = _make_runner(store)
    agent = _Agent(parent)
    _occupy_turn_slot(runner, key, agent)
    generation = runner._current_session_run_generation(key)

    try:
        result, cold = await _send(runner, src, "/status")
    finally:
        store.persistence.coordination.release_compression_lock(
            session_id=parent, holder="compressor")

    assert result == "STATUS"
    assert cold.await_count == 0
    assert agent.interrupts == []
    assert runner._peek_session_state(key).turn.agent is agent
    assert runner._current_session_run_generation(key) == generation


def test_compression_ended_route_without_lease_is_still_reaped(tmp_path):
    """A stale agent left on the compressed parent after the lease is gone is not protected."""
    store, _src, parent, key = _setup(tmp_path, "stale-parent")
    _lineage(store, key, parent, f"{parent}_child")
    runner = _make_runner(store)
    _occupy_turn_slot(runner, key, _Agent(parent))

    assert reaped_session_id(runner, key) == parent


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["ws_orphan_reap", "session_reset", "agent_close"])
async def test_genuinely_ended_session_is_still_reaped(tmp_path, reason):
    store, src, sid, key = _setup(tmp_path, f"g{reason}")
    store.persistence.sessions.end(sid, reason)
    runner = _make_runner(store)
    agent = _Agent(sid)
    _occupy_turn_slot(runner, key, agent)
    generation = runner._current_session_run_generation(key)

    result, cold = await _send(runner, src, "/status")

    assert result == "STATUS"  # status still answered after the cold heal
    assert cold.await_count == 0
    assert agent.interrupts == [_INTERRUPT_REASON_EVICTED]
    assert runner._peek_session_state(key).turn.agent is None
    assert runner._current_session_run_generation(key) != generation


@pytest.mark.asyncio
async def test_ended_compression_continuation_still_reaps(tmp_path):
    store, _src, parent, key = _setup(tmp_path, "ended-child")
    _lineage(store, key, parent, f"{parent}_child", last_ended="agent_close")
    runner = _make_runner(store)
    _occupy_turn_slot(runner, key, _Agent(f"{parent}_child"))

    assert reaped_session_id(runner, key) == parent


@pytest.mark.asyncio
async def test_branch_child_is_not_a_compression_continuation(tmp_path):
    store, _src, parent, key = _setup(tmp_path, "branch")
    child = f"{parent}_branch"
    store.persistence.sessions.end(parent, "compression")
    _child(store, child, parent, key, lineage_kind=SessionLineageKind.BRANCH)
    runner = _make_runner(store)
    _occupy_turn_slot(runner, key, _Agent(child))

    assert reaped_session_id(runner, key) == parent


@pytest.mark.asyncio
async def test_new_command_still_interrupts_turn_after_rotation(tmp_path):
    """/new must keep its deliberate interrupt/reset even when reaped eviction skips this window."""
    store, src, parent, key = _setup(tmp_path, "newcmd")
    _lineage(store, key, parent, f"{parent}_child")
    runner = _make_runner(store)
    agent = _Agent(f"{parent}_child")
    _occupy_turn_slot(runner, key, agent)
    generation = runner._current_session_run_generation(key)

    with (
        patch.object(GatewayRunner, "_handle_reset_command", AsyncMock(return_value="RESET")),
        patch.object(GatewayRunner, "_persist_active_agents", lambda self: None),
    ):
        result = await runner._handle_message(MessageEvent(
            text="/new", message_type=MessageType.TEXT, source=src,
        ))

    assert result
    assert agent.interrupts  # the old turn was ended, not carried across /new
    assert runner._peek_session_state(key).turn.agent is None
    assert runner._current_session_run_generation(key) != generation
