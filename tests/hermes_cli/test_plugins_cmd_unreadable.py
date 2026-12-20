"""A plugin directory discovery cannot read is reported, not silently dropped (#152247).

Discovery skips one unreadable directory so every other plugin stays visible (#111804). What was
missing is the report: ``hermes plugins list``, the Desktop Plugins page and the browser Dashboard's
hub rendered a row list that simply lacked the folder, so the plugin read as uninstalled. These tests
pin the report on all three surfaces plus the loader's own scan, and the repair command each names.
"""

import argparse
import importlib.metadata
import json
import logging
import os

import pytest

from hermes_cli import plugin_catalog, plugins_cmd, plugins_cmd_catalog
from hermes_cli import plugins_discovery
from hermes_dir_acl import unusable_dir_remedy

pytestmark = pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="needs a mode-000 directory a non-root user can create and cannot read",
)


def _list_args(**kwargs) -> argparse.Namespace:
    defaults = {"enabled": False, "user": False, "no_bundled": False, "plain": False, "json": False}
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


@pytest.fixture()
def plugin_home(tmp_path, monkeypatch):
    """A user plugins dir with one readable and one mode-000 plugin, wired as the only scan root."""
    root = tmp_path / "plugins"
    good = root / "good-plugin"
    good.mkdir(parents=True)
    (good / "plugin.yaml").write_text(
        "name: good-plugin\nversion: 1.0.0\ndescription: Readable\n", encoding="utf-8"
    )
    locked = root / "locked-plugin"
    locked.mkdir()
    (locked / "plugin.yaml").write_text("name: locked-plugin\nversion: 2.0.0\n", encoding="utf-8")
    os.chmod(locked, 0o000)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(plugins_cmd, "_plugins_dir", lambda: root)
    monkeypatch.setattr("hermes_cli.plugins.get_bundled_plugins_dir", lambda: tmp_path / "no-bundled")
    monkeypatch.setattr("hermes_cli.plugins.discover_entrypoint_manifests", list)
    monkeypatch.setattr(importlib.metadata, "entry_points", list)
    # Listings resolve the catalog kill list once; never reach the network from these tests.
    monkeypatch.setattr(plugin_catalog, "resolved_removed_entries", list)
    monkeypatch.setattr(plugins_cmd_catalog, "resolved_removed_entries", list)
    yield root, good, locked
    os.chmod(locked, 0o700)  # let pytest clean the tmp tree up


def test_discovery_reports_the_directory_it_could_not_read(plugin_home, caplog):
    """The scan still lists the readable plugin AND hands the skipped directory back to its caller."""
    root, good, locked = plugin_home
    skips: list = []

    with caplog.at_level(logging.WARNING):
        loader_manifests = list(plugins_discovery.scan_directory(root, "user", skips=skips))
    inventory = plugins_cmd._discover_all_plugins()

    assert [m.name for m in loader_manifests] == ["good-plugin"]
    assert [entry[0] for entry in inventory] == ["good-plugin"]
    assert [str(record.path) for record in skips] == [str(locked)]
    assert [record.name for record in inventory.unreadable] == ["locked-plugin"]
    assert inventory.unreadable[0].path == locked
    assert "permission" in inventory.unreadable[0].reason.lower()
    assert inventory.unreadable[0].repair == unusable_dir_remedy(locked)
    assert str(good) not in [str(record.path) for record in skips]
    # The loader's own warning names the repair, so a headless run is not left without a next step.
    assert unusable_dir_remedy(locked) in caplog.text


def test_cmd_list_plain_names_the_unreadable_plugin(plugin_home, capsys):
    """``--plain`` is what scripts and bug reports read: the row must be there, marked unreadable."""
    plugins_cmd.cmd_list(_list_args(plain=True))

    out = capsys.readouterr().out
    printed = {line.split()[-1]: line for line in out.splitlines() if line.strip()}
    assert "locked-plugin" in printed, out
    assert printed["locked-plugin"].startswith("unreadable")
    assert not printed["good-plugin"].startswith("unreadable")


def test_cmd_list_table_names_the_unreadable_plugin_and_its_repair(plugin_home, capsys):
    """The default Rich table shows the status and the repair command beside the plugin name."""
    _root, _good, locked = plugin_home
    plugins_cmd.cmd_list(_list_args())

    out = " ".join(capsys.readouterr().out.split())
    assert "locked-plugin" in out
    assert "unreadable" in out
    assert unusable_dir_remedy(locked) in out


def test_cmd_list_json_carries_the_status_and_the_repair(plugin_home, capsys):
    """The JSON listing feeds tooling: an unreadable directory is a row with status + the repair."""
    _root, _good, locked = plugin_home
    plugins_cmd.cmd_list(_list_args(json=True))
    payload = {row["name"]: row for row in json.loads(capsys.readouterr().out)}

    assert payload["locked-plugin"]["status"] == "unreadable"
    assert payload["locked-plugin"]["source"] == "user"
    assert unusable_dir_remedy(locked) in payload["locked-plugin"]["description"]
    assert payload["good-plugin"]["status"] != "unreadable"


def test_cmd_list_enabled_filter_drops_unreadable_rows(plugin_home, capsys):
    """Nothing unreadable can be enabled, so ``--enabled`` never lists it."""
    plugins_cmd.cmd_list(_list_args(json=True, enabled=True))

    assert json.loads(capsys.readouterr().out) == []


def test_plugin_rows_carry_it_to_the_plugins_page(plugin_home, monkeypatch):
    """Desktop's Plugins page renders ``plugins.manage list``: the skipped folder is one of its rows."""
    from tui_gateway import server
    from tui_gateway.contracts.tools_mcp_plugins import AgentPluginRow

    _root, good, locked = plugin_home
    monkeypatch.setattr(plugins_cmd_catalog, "catalog_rows_maps", lambda: ({}, {}, {}, set()))
    monkeypatch.setattr(plugins_cmd, "_read_install_metadata", dict)
    resp = server.handle_request({"id": "1", "method": "plugins.manage", "params": {"action": "list"}})

    assert "error" not in resp, resp
    rows = {row["name"]: row for row in resp["result"]["plugins"]}
    for row in rows.values():
        AgentPluginRow.model_validate(row)
    assert rows["locked-plugin"]["status"] == "unreadable"
    assert unusable_dir_remedy(locked) in rows["locked-plugin"]["description"]
    assert rows["locked-plugin"]["install_dir"] == str(locked)
    # An empty key means no toggle is offered for a plugin that cannot load.
    assert rows["locked-plugin"]["key"] == ""
    assert rows["good-plugin"]["status"] != "unreadable"
    assert rows["good-plugin"]["install_dir"] == str(good)


def test_dashboard_hub_reports_it_without_offering_actions(plugin_home, monkeypatch):
    """The Dashboard hub row is unreadable, carries the repair, and offers no action."""
    from hermes_cli import config as _cfg_mod
    from hermes_cli import web_server
    from hermes_cli import web_server_dashboard as hub
    from hermes_cli import web_server_memory

    _root, good, locked = plugin_home
    monkeypatch.setattr(web_server, "_get_dashboard_plugins", lambda force_rescan=False: [])
    monkeypatch.setattr(web_server_memory, "_discover_memory_provider_statuses", list)
    monkeypatch.setattr(plugins_cmd, "_discover_context_engines", list)
    monkeypatch.setattr(_cfg_mod, "get_hermes_home", lambda: locked.parent.parent)

    payload = hub._merged_plugins_hub(force_refresh=True)
    rows = {row["name"]: row for row in payload["plugins"]}

    assert rows["locked-plugin"]["runtime_status"] == "unreadable"
    assert unusable_dir_remedy(locked) in rows["locked-plugin"]["description"]
    assert rows["locked-plugin"]["path"] == str(locked)
    assert rows["locked-plugin"]["can_remove"] is False
    assert rows["locked-plugin"]["can_update_git"] is False
    assert rows["locked-plugin"]["has_dashboard_manifest"] is False
    assert rows["locked-plugin"]["dashboard_manifest"] is None
    assert rows["good-plugin"]["runtime_status"] != "unreadable"
    assert str(rows["good-plugin"]["path"]) == str(good)
