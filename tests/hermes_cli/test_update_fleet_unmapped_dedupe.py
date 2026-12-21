"""Regression for #173807: a gateway pid recorded as both a mapped plan row and a
``stopped_unmapped`` row leaves a single-gateway host owing ``("gateway", "")`` forever.

After launchd already respawned the unit under a new pid, the old pid can reach
``stopped_unmapped_pids`` (the stale fleet-matrix survivor path sees it is no longer one of
``_get_service_pids()``). ``_record_owed_gateway_inventory`` used to write both rows for the
same pid, so the marker owed the mapped profile AND the unmapped pseudo-identity. The
discharge check requires a live local gateway identity outside the owed set when ``("gateway",
"")`` is owed, and on a single-gateway host the only live identity is the mapped one already
in that set — the warning could never clear.

The writer must not duplicate a pid that is already a mapped gateway row, and the reader must
ignore such a duplicate in inventories already stuck in the old shape.
"""

from __future__ import annotations

import json

import pytest

import hermes_cli.update_cmd_fleet as fleet
import hermes_cli.update_cmd_fleet_verify as fleet_verify
import hermes_cli.update_receipt as update_receipt
from hermes_cli.update_inventory import RuntimeRecord, UpdatePlan

OLD_PID = 62653
NEW_PID = 63000
OLD_SHA = "b" * 40
SHA = "a" * 40


@pytest.fixture
def obligation_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_GATEWAY_LOCK_DIR", str(tmp_path / "gateway-locks"))
    monkeypatch.setattr(fleet, "_current_checkout_sha", lambda: SHA)
    return tmp_path


def _single_gateway_plan() -> UpdatePlan:
    return UpdatePlan(runtimes=[
        RuntimeRecord(
            kind="gateway", profile="default", pid=OLD_PID, supervisor="launchd",
            code_sha=OLD_SHA, code_version="1.0.7", restart_via="launchd", detail={},
        )
    ])


def _inventory_rows() -> list[dict]:
    fields = fleet._obligation_fields()
    assert fields is not None, "the fleet obligation must stay armed for the assertion"
    return json.loads(fields["inventory"])["runtimes"]


def _live_fleet(*rows: tuple[str, str, int]) -> list[dict]:
    return [{"profile": profile, "pid": pid, "state": state, "code_sha": SHA}
            for profile, state, pid in rows]


def test_mapped_gateway_pid_is_not_also_recorded_as_stopped_unmapped(obligation_env):
    """The plan's mapped gateway pid and the stopped_unmapped list name one process: record it once."""
    fleet._write_fleet_restart_pending_marker(expected_sha=SHA)
    fleet_verify._record_owed_gateway_inventory(_single_gateway_plan(), [OLD_PID])

    rows = _inventory_rows()
    assert [row for row in rows if row.get("stopped_unmapped")] == []
    assert [(row["kind"], row["profile"], row["pid"]) for row in rows] == [
        ("gateway", "default", OLD_PID)]
    assert fleet._marker_owed_gateways({"version": 1, "runtimes": rows}) == {("gateway", "default")}


def test_single_gateway_host_obligation_discharges_once_live_gateway_is_current(
        obligation_env, monkeypatch, capsys):
    """Mapped row + same pid in stopped_unmapped_pids must discharge on the one live current gateway."""
    fleet._write_fleet_restart_pending_marker(expected_sha=SHA)
    fleet_verify._record_owed_gateway_inventory(_single_gateway_plan(), [OLD_PID])

    # Still serving the old code: the obligation stays armed.
    monkeypatch.setattr(update_receipt, "collect_fleet_versions", lambda **kwargs: _live_fleet(
        ("default", "stale", NEW_PID)))
    assert fleet._marker_only_restart_obsolete() is False
    assert fleet._fleet_restart_obligation_armed()

    # The launchd-respawned gateway is verifiably current on the checkout.
    monkeypatch.setattr(update_receipt, "collect_fleet_versions", lambda **kwargs: _live_fleet(
        ("default", "current", NEW_PID)))
    assert fleet._marker_only_restart_obsolete() is True
    assert not fleet._fleet_restart_obligation_armed()
    assert fleet._update_owes_fleet_restart(receipt={}, pending_manual=[]) is False
    assert fleet._pending_fleet_restart_needed(receipt={}, pending_manual=[]) is False

    fleet._warn_pending_fleet_restart_on_startup()
    assert capsys.readouterr().err == ""


def test_existing_duplicate_inventory_row_is_ignored_and_discharges(obligation_env, monkeypatch):
    """A host already carrying the old two-row shape heals on the next check and discharges."""
    duplicate = [
        {"kind": "gateway", "profile": "default", "pid": OLD_PID, "supervisor": "launchd"},
        {"kind": "gateway", "profile": None, "pid": OLD_PID, "stopped_unmapped": True},
    ]
    fleet._write_fleet_restart_pending_marker(expected_sha=SHA, runtimes=duplicate)
    monkeypatch.setattr(update_receipt, "collect_fleet_versions", lambda **kwargs: _live_fleet(
        ("default", "current", NEW_PID)))

    assert fleet._marker_owed_gateways({"version": 1, "runtimes": duplicate}) == {("gateway", "default")}
    assert fleet._marker_only_restart_obsolete() is True
    assert not fleet._fleet_restart_obligation_armed()


def test_distinct_unmapped_pid_is_still_recorded_and_owes_its_own_successor(
        obligation_env, monkeypatch):
    """Control: only a same-pid duplicate is dropped; a genuinely separate unmapped stop still owes."""
    fleet._write_fleet_restart_pending_marker(expected_sha=SHA)
    fleet_verify._record_owed_gateway_inventory(_single_gateway_plan(), [OLD_PID, 7001])

    rows = _inventory_rows()
    assert [row["pid"] for row in rows if row.get("stopped_unmapped")] == [7001]
    assert fleet._marker_owed_gateways({"version": 1, "runtimes": rows}) == {
        ("gateway", "default"), ("gateway", "")}

    monkeypatch.setattr(update_receipt, "collect_fleet_versions", lambda **kwargs: _live_fleet(
        ("default", "current", NEW_PID)))
    assert fleet._marker_only_restart_obsolete() is False
    assert fleet._fleet_restart_obligation_armed()

    monkeypatch.setattr(update_receipt, "collect_fleet_versions", lambda **kwargs: _live_fleet(
        ("default", "current", NEW_PID), ("work", "current", NEW_PID + 1)))
    assert fleet._marker_only_restart_obsolete() is True
    assert not fleet._fleet_restart_obligation_armed()


def test_standing_mapped_inventory_row_blocks_unmapped_row_for_the_same_pid(obligation_env):
    """A same-SHA retry keeps the standing mapped row; its pid must not also join as unmapped."""
    fleet._write_fleet_restart_pending_marker(expected_sha=SHA, runtimes=[
        {"kind": "gateway", "profile": "default", "pid": OLD_PID}])
    fleet_verify._record_owed_gateway_inventory(
        UpdatePlan(runtimes=[RuntimeRecord(kind="gateway", profile="default", pid=OLD_PID)]),
        [OLD_PID])

    rows = _inventory_rows()
    assert not any(row.get("stopped_unmapped") and row.get("pid") == OLD_PID for row in rows)
    assert any(row.get("profile") == "default" and row.get("pid") == OLD_PID for row in rows)
