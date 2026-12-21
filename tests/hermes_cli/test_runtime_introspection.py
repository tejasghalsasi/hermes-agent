"""Tests for read-only runtime introspection (``hermes introspect`` + snapshot)."""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest

from hermes_cli import runtime_introspection as ri
from hermes_cli.introspect import run_introspect
from hermes_cli.plugins_manifest import PluginManifest
from hermes_cli.subcommands.introspect import build_introspect_parser
from hermes_cli.version_info import VersionInfo


def _stub_builders(monkeypatch):
    monkeypatch.setattr(
        ri, "_BUILDERS", {name: (lambda name=name: {"section": name}) for name in ri.SECTIONS}
    )


def test_normalize_sections_dedupes_and_validates():
    assert ri.normalize_sections(["tools", "TOOLS", " version "]) == ("tools", "version")
    assert ri.normalize_sections("tools,version") == ("tools", "version")
    assert ri.normalize_sections(None) == ri.SECTIONS and ri.normalize_sections([]) == ri.SECTIONS
    with pytest.raises(ValueError, match="unknown section"):
        ri.normalize_sections(["tools", "bogus"])


def test_collect_snapshot_is_canonical_and_filtered(monkeypatch):
    _stub_builders(monkeypatch)
    snapshot = ri.collect_runtime_snapshot()
    assert snapshot["schema"] == ri.SNAPSHOT_SCHEMA
    assert [key for key in snapshot if key != "schema"] == list(ri.SECTIONS)
    assert snapshot["tools"] == {"section": "tools"}
    assert list(ri.collect_runtime_snapshot(["routes", "tools"])) == ["schema", "tools", "routes"]


def test_paths_section_resolves_live_hermes_home(tmp_path, monkeypatch):
    home = tmp_path / "profile-home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert ri._paths_section() == {
        "home": str(home), "config": str(home / "config.yaml"), "env": str(home / ".env"),
        "skills": str(home / "skills"), "plugins": str(home / "plugins"),
    }


def test_version_section_reports_provenance(monkeypatch):
    info = VersionInfo(
        base_version="1.2.3", derived_version="1.2.3+4.gabc123", distance=4,
        commit="abc123", branch="main", source="git", dirty=False,
    )
    monkeypatch.setattr("hermes_cli.version_info.get_version_info", lambda: info)
    assert ri._version_section() == {
        "base_version": "1.2.3", "derived_version": "1.2.3+4.gabc123",
        "display_version": "1.2.3+4", "commit": "abc123", "branch": "main",
        "dirty": False, "source": "git",
    }


def test_tools_section_reads_live_registry(monkeypatch):
    import tools.registry as registry_module

    entries = [
        SimpleNamespace(name="zeta", toolset="second"),
        SimpleNamespace(name="beta", toolset="first"),
        SimpleNamespace(name="alpha", toolset="first"),
    ]
    monkeypatch.setattr(registry_module, "discover_builtin_tools", list)
    monkeypatch.setattr(registry_module.registry, "get_all_entries", lambda: entries)
    assert ri._tools_section() == {
        "count": 3, "names": ["alpha", "beta", "zeta"], "toolsets": {"first": 2, "second": 1},
    }


def test_skills_section_sorts_and_counts(monkeypatch):
    monkeypatch.setattr(
        "tools.skills_tool.find_all_skills",
        lambda: [
            {"name": "beta", "category": "research"},
            {"name": "alpha", "category": "dev"},
            {"name": "gamma", "category": "dev"},
        ],
    )
    assert ri._skills_section() == {
        "count": 3, "names": ["alpha", "beta", "gamma"], "categories": ["dev", "research"],
    }


def test_plugins_section_loaded_manager_and_manifest_fallback(monkeypatch):
    manager = SimpleNamespace(
        _discovered=True,
        list_plugins=lambda: [{"key": "cat/beta", "name": "Beta"}, {"key": "alpha", "name": "Alpha"}],
    )
    monkeypatch.setattr("hermes_cli.plugins.get_plugin_manager", lambda: manager)
    assert ri._plugins_section() == {"count": 2, "names": ["alpha", "cat/beta"], "loaded": True}

    manager._discovered = False
    manifests = [
        PluginManifest(name="beta", source="user"),
        PluginManifest(name="alpha", key="cat/alpha", source="bundled"),
    ]
    monkeypatch.setattr("hermes_cli.plugins_discovery.collect_directory_manifests", lambda: manifests)
    monkeypatch.setattr("hermes_cli.plugins_discovery.discover_entrypoint_manifests", list)
    assert ri._plugins_section() == {"count": 2, "names": ["beta", "cat/alpha"], "loaded": False}


def test_providers_section_sorts_live_profiles(monkeypatch):
    monkeypatch.setattr(
        "providers.list_providers",
        lambda: [SimpleNamespace(name="zeta"), SimpleNamespace(name="alpha")],
    )
    assert ri._providers_section() == {"count": 2, "names": ["alpha", "zeta"]}


def test_routes_section_redacts_and_normalizes_routes(monkeypatch):
    config = {
        "model": {"default": "m1", "provider": "p1", "api_key": "SECRET-MODEL-KEY"},
        "fallback_model": [{"provider": "p2", "model": "m2", "api_key": "SECRET-FALLBACK-KEY"}],
        "custom_providers": {"zeta": {"api_key": "SECRET-Z"}, "alpha": {"api_key": "SECRET-A"}},
    }
    monkeypatch.setattr("hermes_cli.config.load_config_readonly", lambda: config)
    section = ri._routes_section()
    assert section == {
        "model": "m1", "provider": "p1", "fallbacks": [{"provider": "p2", "model": "m2"}],
        "custom_providers": ["alpha", "zeta"],
    }
    assert "SECRET" not in json.dumps(section)

    monkeypatch.setattr(
        "hermes_cli.config.load_config_readonly",
        lambda: {"fallback_model": {"provider": "p2", "model": "m2"}},
    )
    assert ri._routes_section()["fallbacks"] == [{"provider": "p2", "model": "m2"}]
    monkeypatch.setattr("hermes_cli.config.load_config_readonly", dict)
    assert ri._routes_section() == {
        "model": None, "provider": None, "fallbacks": [], "custom_providers": [],
    }


def test_render_runtime_snapshot_is_deterministic_and_readable():
    snapshot = {
        "schema": 1,
        "version": {"display_version": "1.2.3", "commit": "abc123", "branch": "main", "source": "git", "dirty": True},
        "paths": {"home": "/tmp/h", "config": "/tmp/h/config.yaml"},
        "tools": {"count": 2, "names": ["alpha", "beta"], "toolsets": {"t": 2}},
        "skills": {"count": 1, "names": ["skill-a"], "categories": ["dev"]},
        "plugins": {"count": 1, "names": ["plugin-a"], "loaded": True},
        "providers": {"count": 1, "names": ["openrouter"]},
        "routes": {
            "model": "m1", "provider": "p1", "fallbacks": [{"provider": "p2", "model": "m2"}],
            "custom_providers": ["custom-a"],
        },
    }
    first = ri.render_runtime_snapshot(snapshot)
    assert first == ri.render_runtime_snapshot(snapshot)
    assert "version: 1.2.3 (commit abc123, branch main, source git, dirty)" in first
    assert "tools (2): alpha, beta" in first and "plugins (1, loaded): plugin-a" in first
    assert "model: p1/m1" in first and "fallbacks: p2/m2" in first


def test_run_introspect_outputs_json_text_and_errors(monkeypatch, capsys):
    _stub_builders(monkeypatch)
    assert run_introspect(SimpleNamespace(sections=["tools"], json=True)) == 0
    assert json.loads(capsys.readouterr().out) == {"schema": 1, "tools": {"section": "tools"}}
    assert run_introspect(SimpleNamespace(sections=["paths"], json=False)) == 0
    assert "Hermes runtime introspection" in capsys.readouterr().out
    assert run_introspect(SimpleNamespace(sections=["bogus"], json=True)) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "unknown section" in captured.err


def test_introspect_parser_accepts_sections_and_json():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    build_introspect_parser(subparsers)
    ns = parser.parse_args(["introspect", "tools", "plugins", "--json"])
    assert (ns.command, ns.sections, ns.json) == ("introspect", ["tools", "plugins"], True)
    assert callable(ns.func)
