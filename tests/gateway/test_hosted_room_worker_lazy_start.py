"""Hosted-room supervisors start lazily: a profile with no room gets no OS thread (#180911).

On a multiplex host gateway (200+ served profiles, zero hosted rooms) `start_ready_hosted_services`
called `service.start()` on every `CanonicalHostedRoomService`, spawning one
`hosted-room-driver-supervisor` thread per served profile. Lazy start: readiness starts only the
services that own a hosted room; the room-create and wake paths start the supervisor for a room
that appears after readiness.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from gateway.session_hosted_service import CanonicalHostedRoomService, start_ready_hosted_services
from persistence_assembly import open_persistence, profile_scope
from tests.waiting import wait_until

SUPERVISOR = "hosted-room-driver-supervisor"

MEMBERS = [
    {"member_id": "m1", "profile": "default", "handle": "hermes"},
    {"member_id": "m2", "profile": "ops", "handle": "ops"},
]


def _supervisors() -> set[threading.Thread]:
    return {t for t in threading.enumerate() if t.name == SUPERVISOR and t.is_alive()}


class _Registry:
    def __init__(self, authorities):
        self._authorities = list(authorities)

    def serving(self):
        return list(self._authorities)


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "gateway-home"))
    dbs, authorities, services = [], [], []

    def build(count):
        for index in range(count):
            home = tmp_path / f"profile-{index:02d}"
            home.mkdir(parents=True, exist_ok=True)
            db = open_persistence(profile_scope(home=home))
            dbs.append(db)
            authority = SimpleNamespace(
                persistence=db, profile_id=str(home),
                epoch=db.runtime.begin_epoch(instance_id=f"lazy-{index}"),
                retiring=False, runner=None,
            )
            service = CanonicalHostedRoomService(authority, None)
            service._transport_installed = True
            authority.hosted_room_service = service
            services.append(service)
            authorities.append(authority)
        return SimpleNamespace(
            session_authorities=_Registry(authorities),
            session_runtime_descriptor={"state": "ready"},
            _draining=False, session_control_server=None,
        )

    yield SimpleNamespace(build=build, services=services, authorities=authorities)
    for service in services:
        try:
            service.stop(timeout=5.0)
        except Exception:
            pass
    for db in dbs:
        try:
            db.close()
        except Exception:
            pass


def _add_room(service):
    service.insert_room(room_id="room-a", name="Room A", members=MEMBERS, owner="alice")


def test_ready_starts_no_supervisor_for_profiles_without_rooms(fleet):
    runner = fleet.build(4)
    before = _supervisors()
    start_ready_hosted_services(runner)
    assert _supervisors() - before == set()
    assert not any(service.runtime.status()["running"] for service in fleet.services)


def test_ready_starts_only_the_services_that_own_a_room(fleet):
    runner = fleet.build(3)
    before = _supervisors()
    _add_room(fleet.services[1])
    start_ready_hosted_services(runner)
    wait_until(lambda: fleet.services[1].runtime.status()["running"], timeout=5, what="the room supervisor")
    assert len(_supervisors() - before) == 1
    assert not fleet.services[0].runtime.status()["running"]
    assert not fleet.services[2].runtime.status()["running"]


def test_a_room_inserted_after_ready_starts_its_supervisor(fleet):
    runner = fleet.build(1)
    start_ready_hosted_services(runner)
    service = fleet.services[0]
    assert not service.runtime.status()["running"]
    _add_room(service)  # the dormant-profile create path (session_group_controls.groups.create)
    service.wakeup()  # ... which the create path calls right after the insert
    wait_until(lambda: service.runtime.status()["running"], timeout=5, what="the room supervisor")
