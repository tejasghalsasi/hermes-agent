"""#151375: before the commit point and the drain, a non-root ``hermes update`` leaves running its own
system unit whose ``ExecStart`` differs from the generated one."""
import getpass
from types import SimpleNamespace

import pytest

from hermes_cli import gateway as gateway_mod
from hermes_cli import update_cmd_fleet as fleet
from hermes_cli.update_cmd_stale_survivors import signal_stale_fleet_survivors, stale_system_unit_home

LEGACY_EXEC = "ExecStart=/home/u/.hermes/hermes-agent/venv/bin/python -m hermes_cli.main gateway run --replace"
MAIN_PID = 4321


def _restart_installed_unit(tmp_path, monkeypatch, edit):
    """Run the update's per-unit restart against an installed system unit (systemctl recorded)."""
    monkeypatch.setattr(gateway_mod, "_SYSTEM_UNIT_DIR", tmp_path)
    home = str(tmp_path / "hermes-home")
    monkeypatch.setattr(gateway_mod, "_hermes_home_for_target_user", lambda _home_dir: home)
    monkeypatch.setattr(gateway_mod, "get_python_path", lambda: "/opt/hermes/env/bin/python")
    monkeypatch.setattr(gateway_mod, "PROJECT_ROOT", tmp_path / "checkout")
    generated = gateway_mod.generate_systemd_unit(system=True, run_as_user=getpass.getuser())
    svc = gateway_mod.get_service_name()
    (tmp_path / f"{svc}.service").write_text("\n".join(map(edit, generated.splitlines())) + "\n", encoding="utf-8")

    calls = []

    def recorded_systemctl(argv, **_kwargs):
        calls.append(argv)
        if "is-active" in argv:
            out = "active\n"
        elif "show" in argv and "--property=ControlGroup" in argv:
            out = f"/system.slice/{svc}.service\n"
        elif "show" in argv:
            out = f"{MAIN_PID}\n"
        else:
            out = ""
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    monkeypatch.setattr(fleet, "_systemctl", recorded_systemctl)
    monkeypatch.setattr(fleet, "_systemd_unit_owned_by_update", lambda *_a, **_k: True)
    monkeypatch.setattr(fleet, "_needs_sudo", lambda scope: scope == "system")  # non-root updater
    monkeypatch.setattr(fleet, "_sudo_noninteractive_ok", lambda _probe: True)  # passwordless sudo
    drained = []  # a SIGUSR1 drain exits the gateway, and Restart=always respawns the unit as installed
    monkeypatch.setattr(fleet, "_drain_or_signal_gateway_for_update", lambda pid, *_a, **_k: drained.append(pid) or True)
    out = fleet._GatewayRestartOutcome(
        incomplete=False, phase_errors=[], pre_restart_gateway_pids=[], restarted_services=[],
        failed_or_stale_units=[], relaunched_profiles=[], externally_supervised_profiles=[], killed_pids=set())
    fleet._restart_one_systemd_gateway_unit(
        svc, scope="system", scope_cmd=["systemctl"], drain_budget=1.0, _manage_cmd_cache={},
        restarted_services=out.restarted_services, failed_or_stale_units=out.failed_or_stale_units,
        left_running=out.left_running_units)
    mutating = [c for c in calls if {"restart", "start", "reset-failed"} & set(c)]
    return svc, out, mutating, drained


@pytest.mark.platforms("linux")
def test_stale_exec_start_is_left_running_and_reported(tmp_path, monkeypatch, capsys):
    svc, out, mutating, drained = _restart_installed_unit(
        tmp_path, monkeypatch, lambda line: LEGACY_EXEC if line.startswith("ExecStart=") else line)

    assert (out.restarted_services, out.failed_or_stale_units, mutating, drained) == ([], [svc], [], [])
    assert f"sudo env HERMES_HOME={tmp_path / 'hermes-home'} hermes gateway restart --system" in capsys.readouterr().out
    assert out.left_running_units == {svc}


@pytest.mark.platforms("linux")
def test_stale_survivor_escalation_skips_only_the_left_running_units_gateways(tmp_path, monkeypatch, capsys):
    """Fleet verification sees the untouched gateway on the old SHA. Draining the gateway in that
    unit's cgroup (its MainPID, or one systemd respawned since) lets systemd respawn the stale
    ExecStart; a stale manual gateway is still drained, as before; an unreadable cgroup counts as
    the unit's and is named."""
    from hermes_cli import update_cmd_posix_pause as pause

    svc, out, _mutating, drained = _restart_installed_unit(
        tmp_path, monkeypatch, lambda line: LEGACY_EXEC if line.startswith("ExecStart=") else line)
    unit_cgroup = f"/system.slice/{svc}.service"
    cgroups = {MAIN_PID: unit_cgroup, 5555: unit_cgroup, 777: "/user.slice/user-1000.slice/session-2.scope", 888: None}
    monkeypatch.setattr(pause, "_pid_cgroup", lambda pid: cgroups[pid])
    rows = [{"profile": "default", "pid": pid, "state": "stale", "code_sha": "a" * 40} for pid in cgroups]

    assert signal_stale_fleet_survivors(rows, out, 1.0) == [777]
    assert drained == [777]
    output = capsys.readouterr().out
    assert "888" in output and "restart stays owed" in output


@pytest.mark.platforms("linux")
def test_left_running_unit_membership_uses_unit_control_group_not_path_segment(monkeypatch):
    from hermes_cli import update_cmd_posix_pause as pause
    from hermes_cli.update_cmd_stale_survivors import _in_left_running_unit

    unit_cgroup = "/system.slice/hermes-gateway.service"
    cgroups = {
        111: "/system.slice/other.service/hermes-gateway.service",  # same-named delegated subtree
        222: unit_cgroup,
        333: f"{unit_cgroup}/gateway.scope",
    }
    monkeypatch.setattr(pause, "_pid_cgroup", lambda pid: cgroups[pid])
    monkeypatch.setattr(pause, "_unit_cgroup", lambda _scope_cmd, unit: unit_cgroup)

    assert _in_left_running_unit(111, {"hermes-gateway"}) is False
    assert _in_left_running_unit(222, {"hermes-gateway"}) is True
    assert _in_left_running_unit(333, {"hermes-gateway"}) is True


WRAPPER_MAIN_PID = 4321


def _fleet_restart_with_left_running(
    monkeypatch, *, svc, gateway_pids, profile_pids, cgroups, unit_cgroups
):
    """Run the real fleet restart; its systemd pass leaves *svc* running on a stale ExecStart."""
    from hermes_cli import gateway, update_cmd_posix_pause as pause

    drained, armed, killed = [], [], []
    procs = [SimpleNamespace(pid=pid, profile=f"p{pid}") for pid in profile_pids]

    def find_gateway_pids(exclude_pids=(), all_profiles=False, **_kw):
        return [pid for pid in gateway_pids if pid not in (exclude_pids or ())]

    def find_profile_processes(exclude_pids=(), **_kw):
        return [proc for proc in procs if proc.pid not in (exclude_pids or ())]

    monkeypatch.setattr(gateway, "find_gateway_pids", find_gateway_pids)
    monkeypatch.setattr(gateway, "_get_service_pids", lambda **_kw: {WRAPPER_MAIN_PID})
    monkeypatch.setattr(gateway, "find_profile_gateway_processes", find_profile_processes)
    monkeypatch.setattr(gateway, "_prepare_profile_gateway_update_restart",
                        lambda profile, pid: armed.append(pid) or "watcher")
    monkeypatch.setattr(gateway, "_wait_for_gateway_exit", lambda **_kw: None)
    monkeypatch.setattr(gateway, "is_macos", lambda: False)
    monkeypatch.setattr(fleet, "_drain_or_signal_gateway_for_update",
                        lambda pid, *_a, **_kw: drained.append(pid) or True)
    monkeypatch.setattr(fleet, "_scoped_manual_gateway_pids", lambda pids, **_kw: list(pids))
    monkeypatch.setattr(fleet, "_idle_on_demand_gateways", lambda pids: set())
    monkeypatch.setattr(fleet, "_process_start_times", lambda pids: {})
    monkeypatch.setattr(fleet, "_gateway_drain_budget", lambda: 1.0)
    monkeypatch.setattr(pause, "already_restarted", lambda: {"units": set(), "labels": set(), "pids": set()})
    monkeypatch.setattr(pause, "_pid_cgroup", lambda pid: cgroups[pid])
    monkeypatch.setattr(pause, "_unit_cgroup", lambda _scope_cmd, unit: unit_cgroups[unit])
    monkeypatch.setattr(fleet.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(fleet, "_force_kill_stuck_gateways", lambda _killed: None)
    monkeypatch.setattr(fleet, "_recover_after_restart_phase_abort",
                        lambda exc, *_a, **_kw: pytest.fail(f"restart phase aborted: {exc!r}"))

    def restart_units(restarted, failed, _scoped, _budget, _pending, left_running):
        failed.append(svc)
        left_running.add(svc)

    monkeypatch.setattr(fleet, "_restart_systemd_gateway_units", restart_units)
    restart = fleet._restart_gateway_fleet_after_update(SimpleNamespace(runtimes=[]), gateway_mode=False)
    return restart, drained, armed, killed


@pytest.mark.platforms("linux")
def test_manual_restart_skips_gateway_child_of_wrapper_mainpid_in_left_running_unit(monkeypatch):
    """The unit's MainPID is a non-exec wrapper, so _get_service_pids misses the gateway child; the
    manual pass must still see it is in the left-running unit's cgroup and leave it alone."""
    svc = "hermes-gateway"
    child = 4444
    unit_cgroup = f"/system.slice/{svc}.service"
    restart, drained, armed, killed = _fleet_restart_with_left_running(
        monkeypatch, svc=svc, gateway_pids=[child], profile_pids=[child],
        cgroups={child: unit_cgroup}, unit_cgroups={f"{svc}.service": unit_cgroup})

    assert (drained, armed, killed) == ([], [], [])
    assert restart.killed_pids == set() and restart.stopped_unmapped_pids == set()


@pytest.mark.platforms("linux")
def test_manual_restart_drains_gateway_in_nested_same_name_cgroup_outside_unit(monkeypatch):
    """A delegated cgroup under another service that happens to be named <unit>.service is not
    the left-running unit: compare the unit's ControlGroup, not a path segment."""
    svc = "hermes-gateway"
    nested = 5555
    unit_cgroup = f"/system.slice/{svc}.service"
    nested_cgroup = f"/system.slice/other.service/{svc}.service"
    restart, drained, armed, killed = _fleet_restart_with_left_running(
        monkeypatch, svc=svc, gateway_pids=[nested], profile_pids=[nested],
        cgroups={nested: nested_cgroup}, unit_cgroups={f"{svc}.service": unit_cgroup})

    assert (drained, armed, killed) == ([nested], [nested], [])
    assert restart.killed_pids == {nested}
    assert restart.relaunched_profiles == [f"p{nested}"]


@pytest.mark.platforms("linux")
def test_manual_restart_leaves_unreadable_cgroup_gateway_and_names_its_pid(monkeypatch, capsys):
    """An unreadable cgroup is the safe default (not drained), but it must not be silent."""
    svc = "hermes-gateway"
    unreadable = 6666
    unit_cgroup = f"/system.slice/{svc}.service"
    restart, drained, armed, killed = _fleet_restart_with_left_running(
        monkeypatch, svc=svc, gateway_pids=[unreadable], profile_pids=[unreadable],
        cgroups={unreadable: None}, unit_cgroups={f"{svc}.service": unit_cgroup})

    assert (drained, armed, killed) == ([], [], [])
    assert restart.killed_pids == set() and restart.stopped_unmapped_pids == set()
    output = capsys.readouterr().out
    assert str(unreadable) in output
    assert "restart stays owed" in output


@pytest.mark.platforms("linux")
def test_manual_restart_treats_unknown_unit_control_group_as_unknown(monkeypatch, capsys):
    """When the unit's ControlGroup cannot be read, membership is unknown: keep the gateway and
    name the skipped PID rather than draining into a possible stale respawn."""
    svc = "hermes-gateway"
    pid = 7777
    restart, drained, armed, killed = _fleet_restart_with_left_running(
        monkeypatch, svc=svc, gateway_pids=[pid], profile_pids=[pid],
        cgroups={pid: f"/system.slice/{svc}.service"}, unit_cgroups={f"{svc}.service": None})

    assert (drained, armed, killed) == ([], [], [])
    assert restart.killed_pids == set()
    output = capsys.readouterr().out
    assert str(pid) in output
    assert "restart stays owed" in output


@pytest.mark.platforms("linux")
def test_comparison_failure_before_the_unit_read_restarts_as_before(monkeypatch, caplog):
    def unreadable_service_name():
        raise OSError("boom")

    monkeypatch.setattr(gateway_mod, "get_service_name", unreadable_service_name)

    assert stale_system_unit_home("hermes-gateway", "system") is None
    assert "Could not compare hermes-gateway" in caplog.text


@pytest.mark.platforms("linux")
def test_drift_outside_exec_start_still_restarts(tmp_path, monkeypatch):
    svc, out, mutating, drained = _restart_installed_unit(
        tmp_path, monkeypatch, lambda line: line.replace("RestartSec=5", "RestartSec=30"))

    assert (out.restarted_services, out.failed_or_stale_units, drained) == ([svc], [], [MAIN_PID])
    assert mutating


@pytest.mark.platforms("linux")
def test_unit_that_cannot_be_compared_restarts_as_before(tmp_path, monkeypatch, caplog):
    """A comparison failure (here a ``User=`` with no passwd entry) must not escape the per-unit loop,
    which catches only timeouts: it would skip every later unit and gateway of the fleet restart."""
    svc, out, mutating, drained = _restart_installed_unit(
        tmp_path, monkeypatch, lambda line: "User=no-such-user-151375" if line.startswith("User=") else line)

    assert (out.restarted_services, out.failed_or_stale_units, drained) == ([svc], [], [MAIN_PID])
    assert mutating
    assert f"Could not compare {svc}" in caplog.text


@pytest.mark.platforms("linux")
def test_left_running_unit_gets_no_generic_systemctl_restart_advice(monkeypatch, capsys):
    """``sudo systemctl restart <unit>`` boots the stale ExecStart: the end-of-update warning must not
    advise it for the unit the restart phase left running (its own warning names the root repair)."""
    from hermes_cli import gateway

    def restart_units(restarted, failed, _scoped, _budget, _pending, left_running):
        failed.extend(["hermes-gateway", "hermes-gateway"])  # a failed user unit, then the system one
        left_running.add("hermes-gateway")

    monkeypatch.setattr(gateway, "find_gateway_pids", lambda **kw: [MAIN_PID])
    monkeypatch.setattr(fleet, "_scoped_manual_gateway_pids", lambda pids, **kw: list(pids))
    monkeypatch.setattr(fleet, "_gateway_drain_budget", lambda: 1.0)
    monkeypatch.setattr(fleet, "_restart_systemd_gateway_units", restart_units)
    monkeypatch.setattr(fleet, "_restart_manual_gateways", lambda out, budget: None)
    monkeypatch.setattr(fleet, "_force_kill_stuck_gateways", lambda killed: None)
    monkeypatch.setattr(gateway, "is_macos", lambda: False)
    monkeypatch.setattr(fleet, "_recover_after_restart_phase_abort",
                        lambda exc, *_a, **_k: pytest.fail(f"restart phase aborted: {exc!r}"))

    restart = fleet._restart_gateway_fleet_after_update(SimpleNamespace(runtimes=[]), gateway_mode=False)

    assert (restart.failed_or_stale_units, restart.unrestarted_units, restart.incomplete) == (
        ["hermes-gateway", "hermes-gateway"], ["hermes-gateway"], True)
    capsys.readouterr()
    fleet._warn_incomplete_gateway_fleet_restart(restart.unrestarted_units, restart.left_running_units)
    advice = capsys.readouterr().out
    assert "systemctl --user restart <unit>" in advice  # the failed user twin keeps its advice
    assert "# system-scope (not hermes-gateway: use the root command above)" in advice
