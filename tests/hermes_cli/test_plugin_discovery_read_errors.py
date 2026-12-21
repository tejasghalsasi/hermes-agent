"""Discovery read failures are recorded on the manager so the auth gate can retry (#162096)."""

from __future__ import annotations

import json

import pytest


def test_plugin_config_read_error_is_recorded_as_a_discovery_read_error(tmp_path, monkeypatch):
    """A config read that raises is unknown, not empty: discovery records it on the manager so the
    dashboard auth gate can tell the sweep may have missed a plugin (#162096)."""
    from hermes_cli import plugins as plugins_mod
    from hermes_cli.plugins import PluginManager, discovery_read_errors_nowait

    home = tmp_path / "hermes_test"
    monkeypatch.setenv("HERMES_HOME", str(home))
    mgr = PluginManager()
    monkeypatch.setattr(plugins_mod, "_plugin_manager", mgr)
    monkeypatch.setattr(mgr, "_collect_directory_manifests", list)
    monkeypatch.setattr(mgr, "_scan_entry_points", list)

    def _deny_config_read():
        raise PermissionError("config read denied")

    monkeypatch.setattr("hermes_cli.config.load_config", _deny_config_read)
    mgr.discover_and_load()

    assert mgr._discovered is True
    assert any("config.yaml could not be read" in error and "config read denied" in error
               for error in mgr.discovery_read_errors)
    assert discovery_read_errors_nowait() == mgr.discovery_read_errors


@pytest.mark.platforms("posix")
@pytest.mark.parametrize("manifest_name", ["plugin.yaml", "plugin.json"])
def test_unreadable_plugin_manifest_is_recorded_during_a_sweep(tmp_path, manifest_name):
    import os

    from hermes_cli.agent_plugins import PLUGIN_SCHEMA_V1
    from hermes_cli.plugins_discovery import scan_directory
    from hermes_cli.plugins_manifest import record_discovery_read_errors

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root bypasses file permission checks")
    plugins = tmp_path / "plugins"
    plugin = plugins / "locked"
    plugin.mkdir(parents=True)
    manifest = plugin / manifest_name
    if manifest_name == "plugin.json":
        manifest.write_text(json.dumps({"$schema": PLUGIN_SCHEMA_V1, "name": "locked"}), encoding="utf-8")
    else:
        manifest.write_text("name: locked\nversion: 0.1.0\n", encoding="utf-8")
    manifest.chmod(0o000)
    try:
        with record_discovery_read_errors() as errors:
            assert scan_directory(plugins, "user") == []
    finally:
        manifest.chmod(0o600)

    assert any(f"plugin manifest {manifest} could not be read" in error for error in errors)
