"""Telegram album (``media_group_id``) debounce: one album, one turn.

Telegram sends each album item as its own update, and the adapter downloads each item before
merging it. Updates of one chat run one after another (``PerChatUpdateProcessor``), so a sibling
whose download is still running has not been merged when the first item's debounce fires.
Without tracking, a slow download split the album across turns (#74965, #150720). Each album
item now counts as *in flight* from the moment its handler starts. The flush waits for in-flight
siblings, bounded by ``MEDIA_GROUP_MAX_WAIT_SECONDS`` so one stuck download cannot hold the album.
"""

import asyncio
import contextlib
import functools
import os
import time
from typing import Any, Iterator, Optional

from agent.context_references import inert_references
from gateway.platforms.event import MessageEvent

# Private event attribute: an item's own notes (too large, …), which an album merge never dedupes away
# (#151871). Not ``event.metadata``: native admission refuses any metadata key outside its allowlist.
ITEM_NOTES_ATTR = "_telegram_item_notes"


def is_forwarded(message: Any) -> bool:
    """Whether somebody else may have written this message's text or file: Telegram marks every forward."""
    return getattr(message, "forward_origin", None) is not None


def append_note(existing: Optional[str], note: str) -> str:
    """``existing`` followed by an adapter note. The note can name a file, and its uploader picks that
    name, so an ``@`` reference in it stays literal."""
    if not note:
        return existing or ""
    note = inert_references(note)
    return f"{existing}\n\n{note}" if existing else note


def add_item_note(event: Any, note: str) -> None:
    """Append ``note`` to the event text (the caption survives) and record it as this item's own note."""
    note = inert_references(note)
    event.text = append_note(event.text, note)
    event.__dict__.setdefault(ITEM_NOTES_ATTR, []).append(note)
    if CAPTION_TEXT_ATTR in event.__dict__:
        caption = event.__dict__[CAPTION_TEXT_ATTR]
        event.__dict__[CAPTION_TEXT_ATTR] = f"{caption}\n\n{note}" if caption else note


def item_notes(event: Any) -> list[str]:
    return list(getattr(event, ITEM_NOTES_ATTR, None) or [])


# Private event attribute: the item's text WITHOUT any inlined file content (caption + notes). An album
# merge builds it alongside the full text, so the album's one caption is judged on its own.
CAPTION_TEXT_ATTR = "_telegram_caption_text"


def inline_item_text(event: Any, injection: str) -> None:
    """Prepend a document's text to the item's caption and flag it inlined (``media_text_inlined``).
    A forwarded document is not the sender's text: its ``@`` references stay literal."""
    if is_forwarded(getattr(event, "raw_message", None)):
        injection = inert_references(injection)
    event.__dict__[CAPTION_TEXT_ATTR] = event.text or ""
    if event.typed_text is None:
        event.typed_text = event.text or ""
    event.text = f"{injection}\n\n{event.text}" if event.text else injection
    event.media_text_inlined = [True]


def caption_text(event: Any) -> str:
    """The event's text without inlined file content (its full text when nothing was inlined)."""
    return event.__dict__.get(CAPTION_TEXT_ATTR, event.text or "")

# Upper bound on how long a due flush waits for in-flight siblings before sending what it has.
MEDIA_GROUP_MAX_WAIT_SECONDS = 8.0
_IN_FLIGHT_POLL_SECONDS = 0.05
_MAX_WAIT_SECONDS_CEILING = 10.0


def _in_flight(adapter: Any) -> dict[str, int]:
    return adapter.__dict__.setdefault("_media_group_in_flight", {})


@contextlib.contextmanager
def tracking_album_item(adapter: Any, msg: Any) -> Iterator[None]:
    """Count ``msg`` as an in-flight album item while its handler runs (download, cache, merge)."""
    group = getattr(msg, "media_group_id", None) if msg is not None else None
    if group is None:
        yield
        return
    key, counts = str(group), _in_flight(adapter)
    counts[key] = counts.get(key, 0) + 1
    try:
        yield
    finally:
        left = counts.get(key, 1) - 1
        if left > 0:
            counts[key] = left
        else:
            counts.pop(key, None)


def tracking_album_items(handler):
    """Decorate the media handler: its album item is in flight from arrival until the handler returns."""
    @functools.wraps(handler)
    async def wrapper(adapter, update, context):
        with tracking_album_item(adapter, adapter._effective_update_message(update)):
            return await handler(adapter, update, context)
    return wrapper


def media_group_wait_seconds(adapter: Any) -> float:
    """Debounce after the last merged item: ``platforms.telegram.extra.media_group_wait_seconds``."""
    return adapter._coerce_float_extra(
        "media_group_wait_seconds", adapter.MEDIA_GROUP_WAIT_SECONDS, max_value=_MAX_WAIT_SECONDS_CEILING)


# A reply to one album item should carry the whole album (#181503): Telegram puts the same
# media_group_id on every member message, but the merged album turn keeps only the first item's
# message_id and the pending album map is emptied at flush. Keep a bounded, time-limited
# (chat_id, media_group_id) -> ordered member attachments map so cache_replied_media can attach
# every member when the user replies to any one of them.
ALBUM_REPLY_TTL_SECONDS = 3600.0
ALBUM_REPLY_MAX_ALBUMS = 64
ALBUM_REPLY_ATTR = "_album_reply_members"


def _album_kind(media_type: str) -> str:
    mime = (media_type or "").lower()
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    return "document"


def remember_album_members(adapter: Any, media_group_id: str, event: MessageEvent) -> None:
    """Record one album item's cached attachments under (chat_id, media_group_id) for replies."""
    urls = list(getattr(event, "media_urls", None) or [])
    source = getattr(event, "source", None)
    chat_id = str(getattr(source, "chat_id", "") or "")
    message_id = str(getattr(event, "message_id", "") or "")
    if not urls or not chat_id or not message_id or not media_group_id:
        return
    types = list(getattr(event, "media_types", None) or [])
    names = list(getattr(event, "media_filenames", None) or [])
    store = adapter.__dict__.setdefault(ALBUM_REPLY_ATTR, {})
    now = time.monotonic()
    for key in [k for k, (at, _members) in store.items() if now - at > ALBUM_REPLY_TTL_SECONDS]:
        store.pop(key, None)
    key = (chat_id, str(media_group_id))
    record = store.get(key)
    members = record[1] if record else []
    if not any(m["message_id"] == message_id for m in members):
        for i, path in enumerate(urls):
            mtype = types[i] if i < len(types) else ""
            name = names[i] if i < len(names) and names[i] else os.path.basename(path)
            members.append({"message_id": message_id, "path": path, "media_type": mtype,
                            "kind": _album_kind(mtype), "display_name": name})
    if record is None and len(store) >= ALBUM_REPLY_MAX_ALBUMS:
        store.pop(min(store, key=lambda k: store[k][0]), None)
    store[key] = (now, members)


def album_reply_members(adapter: Any, chat_id: str, media_group_id: str, message_id: str) -> list[dict]:
    """The retained album attachments when ``message_id`` is a member of ``media_group_id``."""
    store = adapter.__dict__.get(ALBUM_REPLY_ATTR) or {}
    key = (str(chat_id), str(media_group_id or ""))
    record = store.get(key)
    if record is None:
        return []
    recorded_at, members = record
    if time.monotonic() - recorded_at > ALBUM_REPLY_TTL_SECONDS:
        store.pop(key, None)
        return []
    if not any(m["message_id"] == str(message_id or "") for m in members):
        return []
    return list(members)


async def queue_media_group_event(adapter: Any, media_group_id: str, event: MessageEvent) -> None:
    """Merge an album item into its pending event and (re)arm the album's flush."""
    adapter._note_arrival(event)
    if adapter._should_drop_delayed_delivery():
        adapter._hold_inbound_event(event, where="media-group-enqueue")
        return
    remember_album_members(adapter, str(media_group_id), event)
    media_group_id = adapter._merge_into_pending(adapter._media_group_events, media_group_id, event)
    adapter._accept_update()
    prior_task = adapter._media_group_tasks.get(media_group_id)
    if prior_task:
        prior_task.cancel()
    adapter._media_group_tasks[media_group_id] = asyncio.create_task(adapter._flush_media_group_event(media_group_id))


async def flush_media_group_event(adapter: Any, media_group_id: str) -> None:
    """Debounce, then wait (bounded) for in-flight siblings, then dispatch the merged album.

    Waiting happens before ``_flush_buffered`` pops the event, so a sibling that lands meanwhile
    cancels this task (via ``queue_media_group_event``) and nothing is lost."""
    await asyncio.sleep(media_group_wait_seconds(adapter))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + MEDIA_GROUP_MAX_WAIT_SECONDS
    group = media_group_id.split("|", 1)[0]  # a lane split off by resolved routing still waits for its album's siblings
    while _in_flight(adapter).get(group, 0) > 0 and loop.time() < deadline:
        await asyncio.sleep(_IN_FLIGHT_POLL_SECONDS)
    await adapter._flush_buffered(
        adapter._media_group_events, adapter._media_group_tasks, media_group_id, 0, "media-group")
