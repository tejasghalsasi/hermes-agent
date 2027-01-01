"""Stale runtime PID must not look like a systemd restart replacement (#181743)."""
import hermes_cli.gateway as gateway_cli
from tests.module_clock import install_tick_clock


def _stub_wait(monkeypatch, status):
    install_tick_clock(monkeypatch, gateway_cli, (0.0, 0.0, 2.0))
    monkeypatch.setattr(gateway_cli.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        gateway_cli,
        "_read_systemd_unit_properties",
        lambda system=False, properties=None: {"ActiveState": "inactive", "MainPID": "0"},
    )
    monkeypatch.setattr("gateway.status.get_running_pid", lambda: None)
    monkeypatch.setattr(gateway_cli, "_read_gateway_runtime_status", lambda: status)


def test_stale_unchanged_runtime_pid_is_not_replacement_evidence(monkeypatch):
    stale = {"pid": 999, "gateway_state": "running", "updated_at": "2026-01-01T00:00:00+00:00"}
    _stub_wait(monkeypatch, stale)
    observed = []

    result = gateway_cli._wait_for_systemd_service_restart(
        previous_pid=654, timeout=1.0, replacement_observed=observed
    )

    assert result is False
    assert observed == []


def test_short_lived_startup_failed_replacement_still_counts(monkeypatch):
    failed = {"pid": 777, "gateway_state": "startup_failed"}
    _stub_wait(monkeypatch, failed)
    observed = []

    result = gateway_cli._wait_for_systemd_service_restart(
        previous_pid=654, timeout=1.0, replacement_observed=observed
    )

    assert result is False
    assert observed == [True]


def test_new_runtime_record_different_from_wait_start_counts(monkeypatch):
    reads = iter((
        {"pid": 999, "gateway_state": "running"},
        {"pid": 777, "gateway_state": "running"},
        {"pid": 777, "gateway_state": "running"},
    ))
    install_tick_clock(monkeypatch, gateway_cli, (0.0, 0.0, 0.0, 2.0))
    monkeypatch.setattr(gateway_cli.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        gateway_cli,
        "_read_systemd_unit_properties",
        lambda system=False, properties=None: {"ActiveState": "inactive", "MainPID": "0"},
    )
    monkeypatch.setattr("gateway.status.get_running_pid", lambda: None)
    monkeypatch.setattr(gateway_cli, "_read_gateway_runtime_status", lambda: next(reads))
    observed = []

    assert gateway_cli._wait_for_systemd_service_restart(
        previous_pid=654, timeout=1.0, replacement_observed=observed
    ) is False
    assert observed == [True]
