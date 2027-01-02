"""Plugin-owned cron jobs follow their plugin's disable/enable/uninstall lifecycle."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from cron import jobs, scheduler
from hermes_cli import plugins_cmd


def _write_plugin(root: Path, name: str) -> Path:
    directory = root / "plugins" / name
    directory.mkdir(parents=True)
    (directory / "plugin.yaml").write_text(f"name: {name}\nversion: '1.0'\n", encoding="utf-8")
    (directory / "__init__.py").write_text("def register(ctx):\n    pass\n", encoding="utf-8")
    return directory


@pytest.fixture(autouse=True)
def _commit_plugin_selection_without_building_an_environment(monkeypatch: pytest.MonkeyPatch):
    """These tests cover cron ownership; PM's real publication path has its own integration tests."""
    from hermes_cli.config import load_config, save_config

    def admit(enabled, disabled, **_kwargs):
        cfg = load_config()
        cfg["plugins"] = {"enabled": sorted(enabled), "disabled": sorted(disabled)}
        save_config(cfg)

    monkeypatch.setattr("hermes_cli.plugins_admission.admit_plugin_set_change", admit)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    hermes_home = tmp_path / "hermes-home"
    (hermes_home / "plugins").mkdir(parents=True)
    (hermes_home / "config.yaml").write_text("plugins:\n  enabled: []\n  disabled: []\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    # Keep the tick focused on the due scan/dispatch under test.
    for name in ("_maybe_run_worktree_maintenance", "_sweep_mcp_orphans", "_maybe_reap_dead_owners"):
        monkeypatch.setattr(scheduler, name, lambda: None)
    monkeypatch.setattr(scheduler, "_should_yield_tick_to_fresh_gateway", lambda: None)
    return hermes_home


def _owned_job(home: Path, *, name: str = "owned", paused: bool = False) -> dict:
    scripts = home / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    counter = home / "ran.txt"
    script = scripts / "probe.sh"
    script.write_text(f"#!/bin/sh\necho ran >> '{counter}'\n", encoding="utf-8")
    script.chmod(0o755)
    job = jobs.create_job(
        prompt=None, schedule="every 1h", name=name, script="probe.sh",
        no_agent=True, deliver="local", owner_plugin="ownedplugin", paused=paused,
        paused_reason="user pause" if paused else None,
    )
    assert job is not None
    return job


def _job(job_id: str) -> dict | None:
    return next((job for job in jobs.load_jobs() if job["id"] == job_id), None)


def test_disable_pauses_owned_jobs_and_blocks_scheduled_and_manual_runs(home: Path):
    _write_plugin(home, "ownedplugin")
    job = _owned_job(home)
    # Make the job due first, so a missing disable filter would dispatch it on the next tick.
    jobs.trigger_job(job["id"])
    result = plugins_cmd.dashboard_set_agent_plugin_enabled("ownedplugin", enabled=False)
    assert result["ok"] is True, result

    stored = _job(job["id"])
    assert stored is not None
    assert stored["enabled"] is False
    assert stored["state"] == "paused"
    assert stored["plugin_disabled_by"] == "ownedplugin"
    assert stored["plugin_disabled_resume"] is True

    assert scheduler.tick(verbose=False, sync=True) == 0
    assert not (home / "ran.txt").exists()

    with pytest.raises(ValueError, match="disabled plugin"):
        jobs.trigger_job(job["id"])
    with pytest.raises(ValueError, match="disabled"):
        jobs.resume_job(job["id"])
    assert not (home / "ran.txt").exists()


def test_enable_resumes_plugin_paused_jobs_but_keeps_explicit_user_pause(home: Path):
    _write_plugin(home, "ownedplugin")
    running = _owned_job(home, name="owned-running")
    paused = _owned_job(home, name="owned-paused", paused=True)
    result = plugins_cmd.dashboard_set_agent_plugin_enabled("ownedplugin", enabled=False)
    assert result["ok"] is True, result

    assert _job(running["id"])["state"] == "paused"
    assert _job(paused["id"])["state"] == "paused"
    result = plugins_cmd.dashboard_set_agent_plugin_enabled("ownedplugin", enabled=True)
    assert result["ok"] is True, result

    resumed = _job(running["id"])
    assert resumed["enabled"] is True and resumed["state"] == "scheduled"
    assert "plugin_disabled_by" not in resumed and "plugin_disabled_resume" not in resumed
    user_paused = _job(paused["id"])
    assert user_paused["enabled"] is False and user_paused["state"] == "paused"
    assert user_paused["paused_reason"] == "user pause"
    assert "plugin_disabled_by" not in user_paused


def test_uninstall_retires_owned_jobs_including_explicitly_paused_but_keeps_other_jobs(home: Path):
    _write_plugin(home, "ownedplugin")
    _write_plugin(home, "otherplugin")
    normal = _owned_job(home, name="owned-normal")
    paused = _owned_job(home, name="owned-paused", paused=True)
    other = jobs.create_job(prompt="other prompt", schedule="every 1h", name="other",
                            deliver="local", owner_plugin="otherplugin")

    result = plugins_cmd.dashboard_remove_user_plugin("ownedplugin")
    assert result["ok"] is True, result

    assert _job(normal["id"]) is None
    assert _job(paused["id"]) is None
    assert _job(other["id"]) is not None
