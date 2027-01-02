"""#168888: a screenshot addressed to an attachments:false peer member must be refused at compose time."""
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from gateway import hosted_room_links, hosted_rooms
from gateway import session_hosted_attachments as sha

ROOM = {
    "room_id": "room-1",
    "members": [
        {"member_id": "m-local", "profile": "default", "handle": "local", "target": {"kind": "local", "profile": "default"}},
        {"member_id": "m-peer", "profile": "peer", "handle": "alice",
         "target": {"kind": "peer", "peer_id": "p", "installation_id": "i", "profile": "peer", "capability_digest": "a" * 64}},
    ],
}
MANIFEST = [{"attachment_id": "a1", "event_id": "e", "kind": "image", "name": "shot.png", "mime": "image/png", "size": 10, "sha256": "b" * 64}]


class _FakeAttachmentStore:
    def prepare(self):
        return None

    def commit_message_with_receipt(self, **kwargs):
        return {}, []


def _service(monkeypatch, room=ROOM):
    service = SimpleNamespace(
        _room=lambda _room_id: room,
        store=object(),
        placement="profile",
    )
    monkeypatch.setattr(sha, "_room_attachments", lambda _service: nullcontext(_FakeAttachmentStore()))
    return service


def _links(monkeypatch, attachments: bool):
    link = SimpleNamespace(room_id="room-1", member_id="m-peer", catalog=SimpleNamespace(attachments=attachments))
    monkeypatch.setattr(hosted_room_links, "load_room_links_tolerant",
                        lambda store, placement: ((link,), ()))


def test_attachment_to_false_peer_rejected_before_event_commit(monkeypatch):
    service = _service(monkeypatch)
    _links(monkeypatch, attachments=False)
    appended = []
    monkeypatch.setattr(hosted_rooms, "append_event", lambda *a, **k: appended.append(k) or {"seq": 1})

    with pytest.raises(ValueError, match="attachments_unsupported_on_route.*@alice"):
        sha.append_user_event(service, room_id="room-1", event_id="e1", payload={"text": "look @alice", "attachments": MANIFEST},
                              gateway_id="g", epoch=1)
    assert appended == [], "event must not be enqueued for a route that cannot carry files"


def test_text_only_and_local_mention_and_capable_peer_still_allowed(monkeypatch):
    service = _service(monkeypatch)
    _links(monkeypatch, attachments=False)
    appended = []
    monkeypatch.setattr(hosted_rooms, "append_event", lambda *a, **k: appended.append(k) or {"seq": 1})

    sha.append_user_event(service, room_id="room-1", event_id="e2", payload={"text": "hello @alice"}, gateway_id="g", epoch=1)
    sha.append_user_event(service, room_id="room-1", event_id="e3", payload={"text": "look @local", "attachments": MANIFEST}, gateway_id="g", epoch=1)
    _links(monkeypatch, attachments=True)
    sha.append_user_event(service, room_id="room-1", event_id="e4", payload={"text": "look @alice", "attachments": MANIFEST}, gateway_id="g", epoch=1)
    assert len(appended) == 3
