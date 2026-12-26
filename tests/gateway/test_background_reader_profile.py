"""Two served profiles route one stored session id; no turn is running, so no session key is bound."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from gateway.config import GatewayConfig, Platform
from gateway.session import AsyncSessionStore, SessionEntry, SessionSource, SessionStore
from hermes_constants import get_hermes_home
from persistence.conversation.messages import NewMessage
from persistence.conversation.sessions import NewSession

SID = "shared"


def _two_profiles(tmp_path, order):
    store = SessionStore(tmp_path / "sessions", GatewayConfig(multiplex_profiles=True))
    store._loaded = store._routing_db_loaded = True
    now = datetime.now(UTC)
    for name in order:
        home = get_hermes_home() / "profiles" / name
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.yaml").write_text("{}\n", encoding="utf-8")  # a bare directory is not a profile
        source = SessionSource(platform=Platform.TELEGRAM, chat_id=name, user_id="u1", chat_type="dm")
        key = f"agent:{name}:telegram:dm:{name}"
        entry = SessionEntry(key, SID, now, now, origin=source, platform=source.platform)
        entry.active_turn_token, entry.active_turn_started_at = f"crash-{name}", now - timedelta(minutes=1)
        store._entries[key] = entry
        own = store._persistence_for_key(key)
        own.sessions.create(NewSession(session_id=SID, source="telegram"))
        for i in range(6):
            own.messages.append(
                SID, NewMessage.from_live({"role": "assistant" if i % 2 else "user", "content": f"{name} {i}"}))
    return store


def _who(history):
    return {m["content"].split()[0] for m in history}


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [("alpha", "beta"), ("beta", "alpha")])
async def test_crash_left_reply_reads_its_own_profile(tmp_path, order):
    from gateway.run import GatewayRunner

    store = _two_profiles(tmp_path, order)
    seen = {}
    runner = SimpleNamespace(
        session_store=store, async_session_store=AsyncSessionStore(store),
        _crash_left_reply=lambda history, started, origin, **k: seen.__setitem__(origin.chat_id, _who(history)))
    await GatewayRunner._ledger_crash_left_replies(runner, 3600)
    assert seen == {"alpha": {"alpha"}, "beta": {"beta"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("order", [("alpha", "beta"), ("beta", "alpha")])
async def test_background_compaction_reads_its_own_profile(tmp_path, order):
    from gateway.run import GatewayRunner

    store = _two_profiles(tmp_path, order)
    seen = {}

    async def compress(source, entry, history, request, **k):
        seen[source.chat_id] = _who(history)

    runner = SimpleNamespace(async_session_store=AsyncSessionStore(store), _is_session_running=lambda key: False,
                             _run_manual_compression=compress)
    for key, entry in list(store._entries.items()):
        await GatewayRunner._compact_claimed_session(runner, key, entry, None)
    assert seen == {"alpha": {"alpha"}, "beta": {"beta"}}
