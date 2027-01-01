"""A reply to one Telegram album item carries the whole album (#181503)."""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig
from gateway.platforms.event import MessageType
from plugins.platforms.telegram import adapter as tg
from plugins.platforms.telegram.adapter import TelegramAdapter
from tests.gateway.test_telegram_documents import _make_file_obj, _make_message, _make_photo
from tests.waiting import async_wait_until

DEBOUNCE_S = 0.05


def _update(msg):
    return SimpleNamespace(update_id=1, message=msg, effective_message=msg, channel_post=None,
                            business_message=None, edited_business_message=None)


@pytest.mark.asyncio
async def test_reply_to_an_album_item_carries_all_album_photos(monkeypatch):
    adapter = TelegramAdapter(PlatformConfig(enabled=True, token="t",
                                              extra={"media_group_wait_seconds": DEBOUNCE_S}))
    adapter.handle_message = AsyncMock()
    adapter._is_callback_user_authorized = lambda user_id, **_kw: True
    adapter._is_user_authorized_from_message = lambda message: True

    album = []
    for i in range(1, 4):
        photo = _make_photo(_make_file_obj(f"photo-{i}".encode()))
        photo.file_size = len(f"photo-{i}")
        msg = _make_message(photo=[photo], media_group_id="album-77")
        msg.message_id = 100 + i
        msg.photo[0].file_id = f"file-{i}"
        album.append(msg)

    calls = {"n": 0}

    async def fake_fetch(source, what, local_root=None):
        calls["n"] += 1
        return SimpleNamespace(file_path=f"photos/p{calls['n']}.jpg"), f"photo-{calls['n']}".encode()

    monkeypatch.setattr(tg, "fetch_telegram_file", fake_fetch)
    cache_image = AsyncMock(side_effect=["/tmp/album-p1.jpg", "/tmp/album-p2.jpg", "/tmp/album-p3.jpg"])
    monkeypatch.setattr(tg, "cache_image_from_bytes_async", cache_image)
    replied = SimpleNamespace(path="/tmp/replied-p2.jpg", kind="image", display_name="p2.jpg",
                              media_type="image/jpeg")
    monkeypatch.setattr("gateway.platforms.base.cache_media_bytes_async",
                        AsyncMock(return_value=replied))

    for msg in album:
        await adapter._handle_media_message(_update(msg), MagicMock())
    await async_wait_until(lambda: adapter.handle_message.await_count == 1, timeout=5)
    album_event = adapter.handle_message.await_args.args[0]
    assert album_event.media_urls == ["/tmp/album-p1.jpg", "/tmp/album-p2.jpg", "/tmp/album-p3.jpg"]
    assert album_event.message_id == "101"

    reply_msg = _make_message(caption=None)
    reply_msg.message_id = 201
    reply_msg.text = "what do these three photos show?"
    reply_msg.caption = None
    reply_msg.photo = None
    reply_msg.reply_to_message = album[1]
    reply_msg.quote = None
    reply_msg.external_reply = None
    reply_msg.entities = []
    album[1].quote = None
    album[1].external_reply = None

    reply_event = await adapter._build_triggered_event(reply_msg, MagicMock(update_id=2), MessageType.TEXT)
    assert reply_event.media_urls == ["/tmp/album-p1.jpg", "/tmp/album-p2.jpg", "/tmp/album-p3.jpg"]
    assert reply_event.reply_to_message_id == "102"
    assert all(reply_event.media_origin[path] == "quoted" for path in reply_event.media_urls)
    assert "Replied-to image" in (reply_event.text or "")
    assert reply_event.text.count("Replied-to image") == 3
    assert reply_event.message_type == MessageType.PHOTO


def _album_event(message_id, chat_id, path, mime="image/jpg", group="album-1"):
    return SimpleNamespace(message_id=str(message_id), media_urls=[path], media_types=[mime],
                           media_filenames=[], raw_message=None,
                           source=SimpleNamespace(chat_id=str(chat_id)), text="", caption="")


def test_album_reply_members_expire_and_are_bounded(monkeypatch):
    from plugins.platforms.telegram.telegram_media_group import (
        ALBUM_REPLY_ATTR,
        ALBUM_REPLY_MAX_ALBUMS,
        ALBUM_REPLY_TTL_SECONDS,
        album_reply_members,
        remember_album_members,
    )

    adapter = SimpleNamespace()

    remember_album_members(adapter, "album-1", _album_event(101, 100, "/tmp/p1.jpg"))
    remember_album_members(adapter, "album-1", _album_event(102, 100, "/tmp/p2.jpg"))
    members = album_reply_members(adapter, "100", "album-1", "102")
    assert [m["path"] for m in members] == ["/tmp/p1.jpg", "/tmp/p2.jpg"]
    assert [m["message_id"] for m in members] == ["101", "102"]
    assert album_reply_members(adapter, "100", "album-1", "999") == []
    assert album_reply_members(adapter, "200", "album-1", "102") == []
    assert album_reply_members(adapter, "100", "album-2", "102") == []

    store = adapter.__dict__[ALBUM_REPLY_ATTR]
    recorded_at, saved = store[("100", "album-1")]
    store[("100", "album-1")] = (recorded_at - ALBUM_REPLY_TTL_SECONDS - 1.0, saved)
    assert album_reply_members(adapter, "100", "album-1", "102") == []
    assert ("100", "album-1") not in store

    for i in range(ALBUM_REPLY_MAX_ALBUMS + 5):
        remember_album_members(adapter, f"group-{i}", _album_event(1000 + i, 100, f"/tmp/g{i}.jpg"))
    store = adapter.__dict__[ALBUM_REPLY_ATTR]
    assert len(store) == ALBUM_REPLY_MAX_ALBUMS
    assert ("100", "group-0") not in store
    assert ("100", f"group-{ALBUM_REPLY_MAX_ALBUMS + 4}") in store


def test_album_member_recording_is_idempotent_per_message():
    from plugins.platforms.telegram.telegram_media_group import album_reply_members, remember_album_members

    adapter = SimpleNamespace()
    event = _album_event(101, 100, "/tmp/p1.jpg")
    remember_album_members(adapter, "album-1", event)
    remember_album_members(adapter, "album-1", event)
    members = album_reply_members(adapter, "100", "album-1", "101")
    assert len(members) == 1
    assert members[0]["kind"] == "image"
    assert members[0]["display_name"] == "p1.jpg"
