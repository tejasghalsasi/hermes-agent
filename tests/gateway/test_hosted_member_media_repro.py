"""#167068: a gateway-hosted member's MEDIA: reply becomes an event-bound room attachment."""
from __future__ import annotations

from types import SimpleNamespace


def test_member_media_reply_creates_room_attachment_and_message_manifest(hosted_owner, tmp_path, monkeypatch):
    from gateway import hosted_room_discussion
    from gateway.session_authority import admission_row
    from gateway.session_hosted_rpc import HostedRoomAuthorityRPC
    from gateway.session_hosted_service import CanonicalHostedRoomService
    from persistence.gateway.hosted_rooms import HostedTaskIdentity

    authority, loop, principal, _ = hosted_owner
    service = CanonicalHostedRoomService(authority, loop)
    service.insert_room(room_id="room", name="Room", owner="alice", members=[
        {"member_id": "one", "profile": "default", "handle": "one"},
        {"member_id": "two", "profile": "other", "handle": "two"},
    ])
    rpc = HostedRoomAuthorityRPC(authority, loop, room_id="room", member_id="one", profile="default",
                                 principal=principal, authorize=lambda *a: True)
    sid = rpc.create(profile="default", source="bot_room", title="Group: room")["session_id"]
    identity = HostedTaskIdentity("room", "task", "thread", "turn")
    rpc.submit(profile="default", source="bot_room", session_id=sid, prompt="input", task=identity,
               execution_generation=1, on_terminal=lambda receipt: None)
    row = authority.persistence.admissions.claim(epoch=authority.epoch, session_id=sid)
    report = tmp_path / "report.html"
    report.write_text("<html><body>report</body></html>", encoding="utf-8")
    monkeypatch.setattr("hermes_cli.profiles.get_profile_dir", lambda profile: tmp_path)
    monkeypatch.setattr("hermes_cli.web_server_files._agent_fs_path",
                        lambda raw, *, profile_home=None, **kw: report)
    authority.persistence.admissions.settle(
        epoch=authority.epoch, admission_id=row.admission_id, generation=row.generation,
        outcome="completed", result={"result": {"final_response": "Here is the report\nMEDIA:/workspace/report.html"},
                                     "usage": {}})
    saved = next(r for r in authority.persistence.admissions.list(session_id=sid, pending_only=False)
                 if r.admission_id == row.admission_id)
    receipt = rpc._terminal(admission_row(saved), identity, 1, notify=False)

    assert "MEDIA:" not in receipt["text"], "the directive stays inert in the member message"
    attachments = receipt.get("attachments")
    assert attachments and len(attachments) == 1, receipt
    assert attachments[0]["name"] == "report.html"
    assert attachments[0]["kind"] == "file" and attachments[0]["mime"] == "text/html"
    # The manifest is event-bound to the deterministic member-message event and held until the
    # room log publishes it; its bytes are stored under the room host's attachment store.
    assert attachments[0]["attachment_id"].startswith("att_")
    assert attachments[0]["size"] == report.stat().st_size

    task = SimpleNamespace(member=SimpleNamespace(member_id="one"), member_index=0, round_index=0,
                           identity=identity, discussion_event_id="devent")
    room = SimpleNamespace(gateway_id="gw", authority_epoch=1)
    extra, effects = hosted_room_discussion._settled_effects(
        {"text": receipt["text"], "attachments": attachments}, task=task, room=room,
        message_event_id="dmessage:task", actor={})
    assert extra == {"message_event_id": "dmessage:task", "passed": False}
    assert effects[0].payload["attachments"] == attachments
