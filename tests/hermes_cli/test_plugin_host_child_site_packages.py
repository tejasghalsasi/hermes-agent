"""The plugin-host child re-execs this interpreter: it keeps the running interpreter's site trees.

On a packaged install (Windows MSIX) the gateway runs on the bare payload interpreter with the payload
venv's site-packages only on the parent's sys.path. A routed profile's child env drops the launch
PYTHONPATH, so the host child saw the repo root alone and died on its first third-party import
(``ModuleNotFoundError: No module named 'ruamel'``).
"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _site_tree(tmp_path: Path) -> Path:
    site = tmp_path / "payload" / "venv" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    return site


@pytest.mark.platforms("any")
def test_runtime_site_packages_paths_keeps_only_absolute_site_trees(tmp_path, monkeypatch):
    from hermes_cli.plugin_isolation import runtime_site_packages_paths

    site = _site_tree(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(sys, "path", ["", str(site), str(repo), "relative/site-packages", str(site)])
    assert runtime_site_packages_paths() == [str(site)]


@pytest.mark.platforms("any")
def test_host_child_env_keeps_the_running_interpreters_site_packages(tmp_path, monkeypatch):
    from hermes_cli.plugin_host import PluginHost
    import terminal_backends.local as local_mod

    site = _site_tree(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sys, "path", [*sys.path, str(site)])
    monkeypatch.setattr(local_mod, "served_profile_child_env", lambda **kw: {"PYTHONPATH": ""})

    host = PluginHost(SimpleNamespace(home_path=home, owner_home=home, _plugins={}))
    env = host._env(False, None, [])
    entries = env["PYTHONPATH"].split(os.pathsep)
    assert str(site) in entries
    assert entries[0] == str(Path(__file__).resolve().parents[2])


@pytest.mark.platforms("any")
def test_profile_extraction_child_env_keeps_the_running_interpreters_site_packages(tmp_path, monkeypatch):
    from hermes_cli import plugin_host_profiles
    import hermes_constants

    site = _site_tree(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    plugin_dir = home / "plugins" / "probe"
    plugin_dir.mkdir(parents=True)
    monkeypatch.setattr(sys, "path", [*sys.path, str(site)])
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: home)
    seen = {}

    def fake_run(argv, **kw):
        seen["env"] = kw.get("env")
        return SimpleNamespace(stdout=b'{"profiles": []}', stderr=b"", returncode=0)

    monkeypatch.setattr(plugin_host_profiles.subprocess, "run", fake_run)
    assert plugin_host_profiles._extract(plugin_dir, "_hermes_test_probe") == {"profiles": []}
    entries = seen["env"]["PYTHONPATH"].split(os.pathsep)
    assert str(site) in entries
