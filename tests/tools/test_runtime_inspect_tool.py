"""Tests for the opt-in ``runtime_inspect`` tool (runtime introspection)."""

from __future__ import annotations

import json

import pytest

import tools.schemas  # triggers built-in tool discovery
from hermes_constants import get_hermes_home
from tools.registry import registry
from tools.toolsets import CONFIGURABLE_TOOLSETS, TOOLSETS, _DEFAULT_OFF_TOOLSETS, resolve_toolset


def _dispatch(**args):
    result = registry.dispatch("runtime_inspect", args, task_id="t")
    assert isinstance(result, str), result
    return json.loads(result)


def _write_config(data: dict) -> None:
    (get_hermes_home() / "config.yaml").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture(autouse=True)
def _fresh_skills_cache():
    from tools.skills_tool import clear_skills_cache

    clear_skills_cache()
    yield
    clear_skills_cache()


def test_registered_in_an_opt_in_introspection_toolset():
    from tools.toolsets import _get_platform_tools

    assert "runtime_inspect" in registry.get_all_tool_names()
    assert registry.get_toolset_for_tool("runtime_inspect") == "introspection"
    assert "introspection" in TOOLSETS
    assert resolve_toolset("introspection") == ["runtime_inspect"]
    assert "introspection" in {key for key, _, _ in CONFIGURABLE_TOOLSETS}
    assert "introspection" in _DEFAULT_OFF_TOOLSETS
    # Default sessions pay no prompt/tool-schema footprint for the opt-in tool.
    assert "runtime_inspect" not in resolve_toolset("hermes-cli")
    assert "introspection" not in _get_platform_tools({}, "cli")
    schema = registry.get_schema("runtime_inspect") or {}
    assert schema["parameters"]["properties"]["section"]["enum"] == [
        "overview", "tools", "toolsets", "plugins", "skills", "mcp", "providers",
    ]


def test_config_checklist_offers_the_opt_in_toolset():
    from hermes_cli.tools_config import _checklist_toolset_keys

    assert "introspection" in _checklist_toolset_keys("cli")


def test_overview_reports_live_state_and_capability_policy():
    _write_config({
        "model": {"provider": "nous", "default": "hermes-4"},
        "agent": {"disabled_toolsets": ["browser"]},
        "skills": {"disabled": ["retired-skill"]},
        "model_catalog": {"excluded_providers": ["legacy-provider"]},
        "approvals": {"tools": {"terminal": "deny", "send_message(to=*@example.com)": "ask"}},
    })

    result = _dispatch()

    assert result["success"] is True
    assert result["section"] == "overview"
    assert result["model"] == {"provider": "nous", "model": "hermes-4"}
    assert result["tools"]["registered"] > 0
    assert result["tools"]["available"] > 0
    assert result["toolsets"]["defined"] > 0
    assert isinstance(result["plugins"]["discovered"], int)
    assert result["skills"]["catalogued"] >= 0
    assert isinstance(result["mcp_servers"], list)
    assert result["policy"] == {
        "disabled_toolsets": ["browser"],
        "disabled_skills": ["retired-skill"],
        "excluded_providers": ["legacy-provider"],
        "approval_tool_rules": ["send_message(to=*@example.com)", "terminal"],
    }


def test_tools_section_lists_registered_tools_with_toolset_and_availability():
    result = _dispatch(section="tools")

    assert result["success"] is True
    by_name = {row["name"]: row for row in result["tools"]}
    assert by_name["runtime_inspect"] == {
        "name": "runtime_inspect", "toolset": "introspection", "available": True,
    }
    assert result["count"] == len(result["tools"])
    assert result["available"] == sum(1 for row in result["tools"] if row["available"])


def test_toolsets_section_includes_definitions_and_available_counts():
    result = _dispatch(section="toolsets")

    assert result["success"] is True
    by_name = {row["name"]: row for row in result["toolsets"]}
    introspection = by_name["introspection"]
    assert introspection["available"] is True
    assert introspection["tool_count"] == 1
    assert introspection["available_tool_count"] == 1
    assert introspection["includes"] == []
    assert introspection["description"]
    assert "debugging" in by_name and by_name["debugging"]["includes"] == ["web", "file"]


def test_plugins_section_lists_discovered_plugins(monkeypatch):
    from hermes_cli import plugins as plugins_mod

    class _Manager:
        def list_plugins(self):
            return [{
                "name": "demo-plugin", "key": "demo-plugin", "kind": "python",
                "version": "1.2.3", "source": "user", "enabled": True, "tools": 2,
                "hooks": 1, "commands": 0, "error": None,
            }]

    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda *a, **k: None)
    monkeypatch.setattr(plugins_mod, "get_plugin_manager", lambda: _Manager())

    result = _dispatch(section="plugins")

    assert result["success"] is True
    assert result["count"] == 1 and result["enabled"] == 1
    assert result["plugins"][0]["name"] == "demo-plugin"
    assert result["plugins"][0]["version"] == "1.2.3"
    assert result["plugins"][0]["tools"] == 2


def test_skills_section_reads_the_local_skills_catalog():
    skill_dir = get_hermes_home() / "skills" / "test-category" / "demo-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo skill for runtime inspection.\n---\n\nBody.\n",
        encoding="utf-8",
    )

    result = _dispatch(section="skills")

    assert result["success"] is True
    names = {row["name"] for row in result["skills"]}
    assert "demo-skill" in names
    assert "test-category" in result["categories"]


def test_mcp_section_reports_configured_servers_without_connecting():
    _write_config({
        "mcp_servers": {
            "demo-server": {"command": "echo", "args": ["hello"], "enabled": False},
        },
    })

    result = _dispatch(section="mcp")

    assert result["success"] is True
    server = next(row for row in result["servers"] if row["name"] == "demo-server")
    assert server["disabled"] is True
    assert server["connected"] is False
    assert server["status"] == "disabled"


def test_providers_section_returns_names_and_never_secret_values():
    _write_config({
        "model": {"provider": "openrouter", "default": "x-ai/grok"},
        "providers": {"my-gateway": {"base_url": "https://example.invalid/v1"}},
        "custom_providers": [{"name": "local-vllm", "base_url": "http://127.0.0.1:8000/v1"}],
        "model_catalog": {"excluded_providers": ["copilot"]},
    })
    (get_hermes_home() / "auth.json").write_text(json.dumps({
        "version": 1,
        "providers": {"openrouter": {"access_token": "SECRET-SHOULD-NOT-LEAK"}},
        "credential_pool": {"xai": {"api_key": "SECRET2-SHOULD-NOT-LEAK"}},
    }), encoding="utf-8")

    result = _dispatch(section="providers")

    assert result["success"] is True
    assert result["active"] == {"provider": "openrouter", "model": "x-ai/grok"}
    assert "my-gateway" in result["configured"]
    assert "local-vllm" in result["configured"]
    assert result["authenticated"] == ["openrouter", "xai"]
    assert result["excluded"] == ["copilot"]
    assert "SECRET" not in json.dumps(result)


def test_unknown_section_returns_an_error_without_raising():
    result = _dispatch(section="not-a-section")

    assert result["success"] is False
    assert "Unknown section" in result["error"]
    assert "overview" in result["error"]
