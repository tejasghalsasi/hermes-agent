"""Tests for the opt-in ``runtime_introspect`` agent tool."""

from __future__ import annotations

import json

from hermes_cli import runtime_introspection as ri
from tools import runtime_introspect_tool as tool_module
from tools.registry import registry
from tools.toolsets import CONFIGURABLE_TOOLSETS, TOOLSETS


def _stub_builders(monkeypatch):
    builders = {name: (lambda name=name: {"section": name}) for name in ri.SECTIONS}
    monkeypatch.setattr(ri, "_BUILDERS", builders)


def test_tool_is_registered_in_opt_in_introspection_toolset():
    entry = registry.get_entry("runtime_introspect")
    assert entry is not None and entry.toolset == "introspection"
    assert entry.schema["name"] == "runtime_introspect"
    assert TOOLSETS["introspection"]["tools"] == ["runtime_introspect"]
    assert any(key == "introspection" for key, _, _ in CONFIGURABLE_TOOLSETS)


def test_tool_handler_returns_filtered_and_full_snapshots(monkeypatch):
    _stub_builders(monkeypatch)
    entry = registry.get_entry("runtime_introspect")
    payload = json.loads(entry.handler({"sections": ["tools", "paths"]}))
    assert payload == {
        "schema": ri.SNAPSHOT_SCHEMA,
        "tools": {"section": "tools"},
        "paths": {"section": "paths"},
    }
    full = json.loads(tool_module.runtime_introspect_tool())
    assert sorted(key for key in full if key != "schema") == sorted(ri.SECTIONS)


def test_tool_handler_reports_unknown_sections_as_error():
    payload = json.loads(tool_module.runtime_introspect_tool(["tools", "nope"]))
    assert "unknown section" in payload["error"]
