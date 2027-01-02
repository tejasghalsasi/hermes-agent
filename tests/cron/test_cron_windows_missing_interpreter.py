"""A Windows cron script whose bundled interpreter vanished reports an actionable stale-bundle error."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def cron_env(tmp_path, monkeypatch):
    hermes_home = tmp_path / ".hermes"
    hermes_home.mkdir()
    (hermes_home / "cron").mkdir()
    (hermes_home / "cron" / "output").mkdir()
    (hermes_home / "scripts").mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    import cron.jobs as jobs_mod
    monkeypatch.setattr(jobs_mod, "HERMES_DIR", hermes_home)
    monkeypatch.setattr(jobs_mod, "CRON_DIR", hermes_home / "cron")
    monkeypatch.setattr(jobs_mod, "JOBS_FILE", hermes_home / "cron" / "jobs.json")
    monkeypatch.setattr(jobs_mod, "OUTPUT_DIR", hermes_home / "cron" / "output")
    return hermes_home


def _windows_missing(monkeypatch, tmp_path):
    from cron import scheduler_script
    missing = str(tmp_path / "old-msix-bundle" / "python.exe")
    monkeypatch.setattr(scheduler_script, "sys", SimpleNamespace(platform="win32", executable=missing))
    monkeypatch.setattr("hermes_cli._launchers.resolve_store_python", lambda _root: None)
    monkeypatch.setattr(scheduler_script, "windows_hide_flags", lambda: 0)
    return scheduler_script, missing


def test_windows_cron_script_argv_reports_missing_interpreter(cron_env, tmp_path, monkeypatch):
    sched_script, missing = _windows_missing(monkeypatch, tmp_path)
    script = cron_env / "scripts" / "probe.py"
    script.write_text("print('ok')\n")

    argv, overlay, err = sched_script._script_argv(script, None)

    assert argv is None
    assert overlay == {}
    assert err is not None
    assert missing in err
    assert "missing" in err.lower()
    assert "restart" in err.lower()
    assert "active" in err.lower() and "package" in err.lower()


def test_windows_cron_run_job_reports_missing_interpreter_without_spawning(cron_env, tmp_path, monkeypatch):
    sched_script, missing = _windows_missing(monkeypatch, tmp_path)
    script = cron_env / "scripts" / "probe.py"
    script.write_text("print('ok')\n")
    spawned = []

    def fake_popen(*args, **kwargs):
        spawned.append(args)
        raise FileNotFoundError(2, "The system cannot find the file specified")

    monkeypatch.setattr(sched_script.subprocess, "Popen", fake_popen)

    success, output = sched_script._run_job_script("probe.py")

    assert success is False
    assert spawned == []
    assert missing in output
    assert "restart" in output.lower()
    assert "active" in output.lower() and "package" in output.lower()
    assert "Script execution failed:" not in output
