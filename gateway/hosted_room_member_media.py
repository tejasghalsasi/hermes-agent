"""Publish ``MEDIA:`` files from a local hosted-room member reply as event-bound room attachments.

Hosted-room member replies are text-only on the wire; a worker (bot) that answers with a
``MEDIA:<path>`` tag leaves the tag as inert text in the canonical room view. When the reply is
settled on the room-host gateway, copy each deliverable file from the producing member's
sandbox into the host's attachment store and commit it for the deterministic member-message
event id so it renders/downloads like a user upload (#167068). Best-effort: missing or invalid
files are logged and left out; the text reply still publishes.
"""
from __future__ import annotations

import hashlib
import logging
import mimetypes
from pathlib import Path

from gateway.hosted_room_attachments import (
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENTS_PER_MESSAGE,
    MAX_MESSAGE_ATTACHMENT_BYTES,
    HostedRoomAttachmentStore,
    _sniff_known_mime,
)

logger = logging.getLogger(__name__)


def _resolve_member_media_path(raw_path: str, *, profile: str) -> Path:
    """Resolve a member reply path (``/workspace/...`` or host path) inside that member's scope."""
    from hermes_cli.profiles import get_profile_dir
    from hermes_cli.web_server_files import _agent_fs_path

    profile_home = Path(get_profile_dir(profile))
    return Path(_agent_fs_path(raw_path, profile_home=profile_home))


def publish_member_media(*, authority, profile: str, room_id: str, task_id: str, text: str) -> tuple[str, list[dict]]:
    """Return ``(cleaned_text, manifest)``; create/commit room attachments for MEDIA tags if local."""
    from gateway.platforms.base import BasePlatformAdapter

    try:
        media, cleaned = BasePlatformAdapter.extract_media(text)
    except Exception:
        logger.warning("Member media extraction failed for task %s", task_id, exc_info=True)
        return text, []
    if not media:
        return text, []

    try:
        authority_store = authority_persistence(authority)
        room = authority_store.hosted_rooms.room_state(placement="profile", room_id=room_id)
        recipients = [str(member["member_id"]) for member in room.get("members", [])
                      if isinstance(member, dict) and member.get("member_id")]
        if not recipients:
            return text, []
        store = HostedRoomAttachmentStore(authority_store)
        event_id = "dmessage:" + task_id.removeprefix("dtask:")
        manifest: list[dict] = []
        total_bytes = 0
        for index, (raw_path, _is_voice) in enumerate(media[:MAX_ATTACHMENTS_PER_MESSAGE]):
            try:
                path = _resolve_member_media_path(str(raw_path), profile=profile)
                if not path.is_file():
                    raise FileNotFoundError(raw_path)
                data = path.read_bytes()
            except Exception as exc:
                logger.warning("Member media file %r not readable for task %s: %s", raw_path, task_id, exc, exc_info=True)
                continue
            if not data or len(data) > MAX_ATTACHMENT_BYTES or total_bytes + len(data) > MAX_MESSAGE_ATTACHMENT_BYTES:
                logger.warning("Member media file %r skipped (size limit) for task %s", raw_path, task_id)
                continue
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            sniffed = _sniff_known_mime(data)
            if mime.startswith("image/") and sniffed == mime:
                kind = "image"
            elif mime == "application/pdf" and sniffed == "application/pdf":
                kind = "pdf"
            else:
                kind = "file"
                if mime.startswith("image/") or mime == "application/pdf" or (
                        mime.startswith("text/") and sniffed != "text/plain"):
                    mime = "application/octet-stream"
            upload_id = "member-media-" + hashlib.sha256(
                f"{task_id}:{index}".encode()).hexdigest()[:24]
            try:
                uploaded = store.put(room_id=room_id, upload_id=upload_id, kind=kind,
                                     name=path.name, mime=mime, data=data)
            except Exception as exc:
                logger.warning("Member media file %r could not be stored for task %s: %s", raw_path, task_id, exc, exc_info=True)
                continue
            manifest.append({key: uploaded[key] for key in ("attachment_id", "kind", "name", "size", "mime")})
            total_bytes += len(data)
        if not manifest:
            return text, []
        try:
            store.commit_message_with_receipt(
                room_id=room_id, event_id=event_id, manifest=manifest,
                recipient_member_ids=recipients, viewer_access=True, hold_until_event=True)
        except Exception:
            logger.warning("Member media manifest could not be committed for task %s", task_id, exc_info=True)
            return text, []
        return cleaned.strip() or "Shared a file.", manifest
    except Exception:
        logger.warning("Member media publication failed for task %s", task_id, exc_info=True)
        return text, []


def authority_persistence(authority):
    from gateway.session_authority import authority_persistence as _authority_persistence

    return _authority_persistence(authority)
