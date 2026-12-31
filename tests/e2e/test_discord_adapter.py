"""Minimal e2e tests for Discord mention stripping + /command detection.

Covers the fix for slash commands not being recognized when sent via
@mention in a channel, especially after auto-threading.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import plugins.platforms.discord.adapter as discord_platform
from plugins.platforms.discord.adapter import DiscordAdapter
from tests.e2e.conftest import (
    BOT_USER_ID,
    CHANNEL_ID,
    get_response_text,
    make_discord_message,
    make_fake_dm_channel,
    make_fake_thread,
)

pytestmark = pytest.mark.asyncio


async def dispatch(adapter, msg, *, timeout=15.0):
    """Deliver *msg* and return once a reply is sent, or after *timeout*. The first reply takes about 0.4 s."""
    await adapter._handle_message(msg)
    deadline = asyncio.get_running_loop().time() + timeout
    while not adapter.send.called and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.05)


class TestMentionStrippedCommandDispatch:
    async def test_mention_then_command(self, discord_adapter, bot_user):
        """<@BOT> /help → mention stripped, /help dispatched."""
        msg = make_discord_message(
            content=f"<@{BOT_USER_ID}> /help",
            mentions=[bot_user],
        )
        await dispatch(discord_adapter, msg)
        response = get_response_text(discord_adapter)
        assert response is not None
        assert "/new" in response

    async def test_nickname_mention_then_command(self, discord_adapter, bot_user):
        """<@!BOT> /help → nickname mention also stripped, /help works."""
        msg = make_discord_message(
            content=f"<@!{BOT_USER_ID}> /help",
            mentions=[bot_user],
        )
        await dispatch(discord_adapter, msg)
        response = get_response_text(discord_adapter)
        assert response is not None
        assert "/new" in response

    async def test_text_before_command_not_detected(self, discord_adapter, bot_user):
        """'<@BOT> something else /help' → mention stripped, but 'something else /help'
        doesn't start with / so it's treated as text, not a command."""
        msg = make_discord_message(
            content=f"<@{BOT_USER_ID}> something else /help",
            mentions=[bot_user],
        )
        await dispatch(discord_adapter, msg)
        # Message is accepted (not dropped by mention gate), but since it doesn't
        # start with / it's routed as text — no command output, and no agent in this
        # mock setup means no send call either.
        response = get_response_text(discord_adapter)
        assert response is None or "/new" not in response

    async def test_no_mention_in_channel_dropped(self, discord_adapter):
        """Message without @mention in server channel → silently dropped."""
        msg = make_discord_message(content="/help", mentions=[])
        await dispatch(discord_adapter, msg, timeout=2.0)
        assert get_response_text(discord_adapter) is None

    async def test_dm_no_mention_needed(self, discord_adapter):
        """DMs don't require @mention — /help works directly."""
        dm = make_fake_dm_channel()
        msg = make_discord_message(content="/help", channel=dm, mentions=[])
        await dispatch(discord_adapter, msg)
        response = get_response_text(discord_adapter)
        assert response is not None
        assert "/new" in response


class TestAutoThreadingPreservesCommand:
    async def test_command_detected_after_auto_thread(self, discord_adapter, bot_user, monkeypatch):
        """@mention /help in channel with auto-thread → thread created AND command dispatched."""
        monkeypatch.setenv("DISCORD_AUTO_THREAD", "true")
        fake_thread = make_fake_thread(thread_id=90001, name="help")
        msg = make_discord_message(
            content=f"<@{BOT_USER_ID}> /help",
            mentions=[bot_user],
        )

        # Simulate discord.py restoring the original raw content (with mention)
        # after create_thread(), which undoes any prior mention stripping.
        original_content = msg.content

        async def clobber_content(**kwargs):
            msg.content = original_content
            return fake_thread

        msg.create_thread = AsyncMock(side_effect=clobber_content)
        await dispatch(discord_adapter, msg)

        msg.create_thread.assert_awaited_once()
        response = get_response_text(discord_adapter)
        assert response is not None
        assert "/new" in response


class TestRepliedToMediaDispatch:
    async def test_reply_to_image_message_caches_referenced_attachment(
        self, discord_adapter, bot_user, monkeypatch
    ):
        """A text reply to an image-bearing Discord message should give the agent that image."""
        cached_path = "/tmp/replied-discord-image.png"

        async def fake_cache_image_from_url(url, *, ext=".jpg"):
            assert url == "https://cdn.discordapp.com/attachments/image.png"
            assert ext == ".png"
            return cached_path

        monkeypatch.setattr(
            "plugins.platforms.discord.adapter.cache_image_from_url",
            fake_cache_image_from_url,
        )
        discord_adapter.handle_message = AsyncMock()

        attachment = SimpleNamespace(
            content_type="image/png",
            filename="image.png",
            url="https://cdn.discordapp.com/attachments/image.png",
            size=1234,
        )
        referenced_message = SimpleNamespace(
            id=12345,
            content="",
            attachments=[attachment],
        )
        msg = make_discord_message(
            content=f"<@{BOT_USER_ID}> what's in this image?",
            mentions=[bot_user],
        )
        msg.type = 19
        msg.reference = SimpleNamespace(message_id=12345, resolved=referenced_message)

        await discord_adapter._handle_message(msg)

        discord_adapter.handle_message.assert_awaited_once()
        await_args = discord_adapter.handle_message.await_args
        assert await_args is not None
        event = await_args.args[0]
        assert event.reply_to_message_id == "12345"
        assert event.media_urls == [cached_path]
        assert event.media_types == ["image/png"]
        assert event.message_type.value == "photo"


# ── History backfill: bot posts from outside the requester's session (#180973) ──────────────


def _author(user_id: int, name: str, *, bot: bool = False):
    return SimpleNamespace(id=user_id, name=name, display_name=name, bot=bot)


def _history_message(*, author, content: str, msg_id: int):
    return SimpleNamespace(id=msg_id, author=author, content=content, attachments=[],
                           type=discord_platform.discord.MessageType.default)


class _HistoryChannel:
    """A text channel whose ``history()`` serves a fixed message list over the adapter's window."""

    def __init__(self, messages, *, channel_id: int = CHANNEL_ID, next_message_ids=()):
        self.id = channel_id
        self.name = "general"
        self.guild = SimpleNamespace(id=44444, name="Test Server")
        self.topic = None
        self.type = 0
        self._messages = list(messages)
        self._next_ids = list(next_message_ids)
        self.sent = []

    async def send(self, content=None, reference=None, **_kwargs):
        message = SimpleNamespace(id=self._next_ids.pop(0), content=content, reference=reference)
        self.sent.append(message)
        return message

    def history(self, *, limit, before, after=None, oldest_first=None):
        before_id = int(getattr(before, "id", before))
        after_id = int(getattr(after, "id", after)) if after is not None else None
        if oldest_first is None:
            oldest_first = after is not None
        rows = [m for m in self._messages
                if int(m.id) < before_id and (after_id is None or int(m.id) > after_id)]
        rows.sort(key=lambda m: int(m.id), reverse=not oldest_first)

        async def _iter():
            for row in rows[:limit]:
                yield row

        return _iter()


def _wire_channel(discord_adapter, bot_user, channel):
    discord_adapter._client = SimpleNamespace(
        user=bot_user,
        get_channel=lambda channel_id: channel if int(channel_id) == channel.id else None,
        fetch_channel=AsyncMock(return_value=channel),
    )
    discord_adapter._text_batch_delay_seconds = 0
    return channel


class TestBackfillOutOfBandBotMessages:
    @pytest.fixture(autouse=True)
    def _clean_discord_env(self, monkeypatch):
        """Pin the backfill env: later gateway test modules can leave DISCORD_* flags behind."""
        for var in ("DISCORD_REQUIRE_MENTION", "DISCORD_FREE_RESPONSE_CHANNELS", "DISCORD_FREE_RESPONSE_AUTO_THREAD",
                    "DISCORD_AUTO_THREAD", "DISCORD_HISTORY_BACKFILL", "DISCORD_ALLOW_BOTS", "DISCORD_NO_THREAD_CHANNELS"):
            monkeypatch.delenv(var, raising=False)

    async def test_free_response_plain_message_runs_backfill(self, discord_adapter, bot_user):
        """A plain message in free_response_channels still gets recent channel context (#180973)."""
        alice = _author(11111, "Alice")
        channel = _wire_channel(discord_adapter, bot_user, _HistoryChannel(
            [_history_message(author=alice, content="earlier channel note", msg_id=100)]))
        discord_adapter.config.extra["free_response_channels"] = str(CHANNEL_ID)
        discord_adapter.config.extra["history_backfill"] = True
        discord_adapter.handle_message = AsyncMock()

        msg = make_discord_message(content="plain follow-up without a mention", channel=channel, author=alice,
                                   message_id=1000, mentions=[])
        assert await discord_adapter._handle_message(msg) is True

        event = discord_adapter.handle_message.await_args.args[0]
        assert event.channel_context and "[Alice] earlier channel note" in event.channel_context

    async def test_bot_reply_to_another_user_does_not_end_the_backfill(self, discord_adapter, bot_user):
        """Per-user sessions: the bot's answer to Alice is context Bob's session never saw (#180973)."""
        alice, bob = _author(11111, "Alice"), _author(22222, "Bob")
        channel = _wire_channel(discord_adapter, bot_user, _HistoryChannel(
            [
                _history_message(author=bot_user, content="older bot answer", msg_id=300),
                _history_message(author=alice, content="Alice's question", msg_id=400),
                _history_message(author=bot_user, content="Answer for Alice", msg_id=500),
            ],
            next_message_ids=[500],
        ))
        discord_adapter.config.extra["auto_thread"] = False
        discord_adapter.handle_message = AsyncMock()
        alice_question = make_discord_message(content=f"<@{BOT_USER_ID}> question", channel=channel, author=alice,
                                              message_id=400, mentions=[bot_user])
        await discord_adapter._handle_message(alice_question)

        sent = await DiscordAdapter.send(discord_adapter, chat_id=str(CHANNEL_ID), content="Answer for Alice",
                                         reply_to="400")
        assert sent.success
        assert discord_adapter._last_self_message_id[str(CHANNEL_ID)] == "500"

        follow_up = make_discord_message(content="Bob's follow-up", channel=channel, author=bob, message_id=600)
        context = await discord_adapter._fetch_channel_context(channel, before=follow_up)
        assert "[HermesBot [bot]] Answer for Alice" in context
        assert "[Alice] Alice's question" in context
        assert "older bot answer" not in context  # the unknown older bot message is still a boundary

    async def test_a_flat_cron_brief_is_not_a_backfill_boundary(self, discord_adapter, bot_user):
        """A flat out-of-band bot post (cron brief, no reply anchor) stays in the backfill window (#180973)."""
        alice = _author(11111, "Alice")
        channel = _wire_channel(discord_adapter, bot_user, _HistoryChannel(
            [
                _history_message(author=bot_user, content="older bot answer", msg_id=300),
                _history_message(author=alice, content="Topic A discussion", msg_id=800),
                _history_message(author=bot_user, content="Cron brief: draft the Acme email", msg_id=900),
            ],
            next_message_ids=[900],
        ))
        discord_adapter.config.extra["auto_thread"] = False
        result = await DiscordAdapter.send(discord_adapter, chat_id=str(CHANNEL_ID),
                                           content="Cron brief: draft the Acme email")
        assert result.success
        assert discord_adapter._last_self_message_id[str(CHANNEL_ID)] == "900"

        follow_up = make_discord_message(content="Yes, draft the email", channel=channel, author=alice,
                                         message_id=1000)
        context = await discord_adapter._fetch_channel_context(channel, before=follow_up)
        assert "Cron brief: draft the Acme email" in context
        assert "[Alice] Topic A discussion" in context

    async def test_shared_sessions_keep_the_bot_message_as_the_boundary(self, discord_adapter, bot_user):
        """group_sessions_per_user: false — the shared transcript holds every bot message, so the old rule."""
        alice, bob = _author(11111, "Alice"), _author(22222, "Bob")
        channel = _wire_channel(discord_adapter, bot_user, _HistoryChannel(
            [
                _history_message(author=bot_user, content="older bot answer", msg_id=300),
                _history_message(author=bot_user, content="Answer for Alice", msg_id=500),
            ],
            next_message_ids=[500],
        ))
        discord_adapter.config.extra["group_sessions_per_user"] = False
        discord_adapter.config.extra["auto_thread"] = False
        discord_adapter.handle_message = AsyncMock()
        alice_question = make_discord_message(content=f"<@{BOT_USER_ID}> question", channel=channel, author=alice,
                                              message_id=400, mentions=[bot_user])
        await discord_adapter._handle_message(alice_question)
        await DiscordAdapter.send(discord_adapter, chat_id=str(CHANNEL_ID), content="Answer for Alice",
                                  reply_to="400")

        follow_up = make_discord_message(content="Bob's follow-up", channel=channel, author=bob, message_id=600)
        context = await discord_adapter._fetch_channel_context(channel, before=follow_up)
        assert context == ""  # nothing after the bot's last message: the shared boundary holds
