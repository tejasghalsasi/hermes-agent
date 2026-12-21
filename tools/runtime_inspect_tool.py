"""Runtime introspection — a read-only view of what this live Hermes process has loaded.

One ``runtime_inspect`` tool in the opt-in ``introspection`` toolset (default-off, so a stock
session's prompt and tool list are unchanged). Every section reads live in-process state: the
tool registry and its availability checks, toolset definitions, discovered plugins, the skills
catalog, cached MCP server status, and the configured model/provider route. It spawns no shell
and returns no secret values (provider names only, never credentials).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from tools.registry import registry

logger = logging.getLogger(__name__)

_TOOL_NAME = "runtime_inspect"


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _config() -> dict[str, Any]:
    from hermes_cli.config import load_config_readonly
    cfg = load_config_readonly()
    return cfg if isinstance(cfg, dict) else {}


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _names(value: Any) -> list[str]:
    """A config name list, accepting the array-literal string some legacy configs hold."""
    if isinstance(value, str):
        try:
            from agent.skill_utils import parse_config_string_list
            value = parse_config_string_list(value)
        except Exception:
            value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    return sorted({str(item).strip() for item in value if str(item).strip()})


def _tool_inventory() -> tuple[dict[str, str], set[str]]:
    """``(tool name -> toolset, names whose availability check passed)`` from the live registry."""
    names = registry.get_all_tool_names()
    available = {
        definition["function"]["name"]
        for definition in registry.get_definitions(set(names), quiet=True)
    }
    return registry.get_tool_to_toolset_map(), available


def _tools_payload(inventory: tuple[dict[str, str], set[str]] | None = None) -> dict[str, Any]:
    toolset_by_tool, available = inventory or _tool_inventory()
    rows = [
        {"name": name, "toolset": toolset_by_tool.get(name, ""), "available": name in available}
        for name in sorted(toolset_by_tool)
    ]
    return {"count": len(rows), "available": sum(1 for row in rows if row["available"]), "tools": rows}


def _toolsets_payload(inventory: tuple[dict[str, str], set[str]] | None = None) -> dict[str, Any]:
    from tools.toolsets import get_all_toolsets, resolve_toolset
    _, available = inventory or _tool_inventory()
    rows = []
    for name, definition in sorted(get_all_toolsets().items()):
        try:
            resolved = resolve_toolset(name)
        except Exception:
            logger.debug("toolset %s could not be resolved", name, exc_info=True)
            resolved = []
        available_count = sum(1 for tool in resolved if tool in available)
        rows.append({
            "name": name,
            "description": definition.get("description", ""),
            "includes": list(definition.get("includes", [])),
            "tool_count": len(resolved),
            "available_tool_count": available_count,
            "available": available_count > 0,
        })
    return {"count": len(rows), "available": sum(1 for row in rows if row["available"]), "toolsets": rows}


def _plugins_payload() -> dict[str, Any]:
    from hermes_cli.plugins import discover_plugins, get_plugin_manager
    try:
        discover_plugins()  # idempotent; schemas.py has already run it in a live agent
    except Exception:
        logger.debug("plugin discovery failed during runtime_inspect", exc_info=True)
    rows = []
    for plugin in get_plugin_manager().list_plugins():
        rows.append({
            "name": plugin.get("name") or plugin.get("key") or "",
            "key": plugin.get("key", ""),
            "kind": plugin.get("kind", ""),
            "version": plugin.get("version", ""),
            "source": plugin.get("source", ""),
            "enabled": bool(plugin.get("enabled")),
            "tools": int(plugin.get("tools") or 0),
            "hooks": int(plugin.get("hooks") or 0),
            "commands": int(plugin.get("commands") or 0),
            "error": plugin.get("error"),
        })
    return {"count": len(rows), "enabled": sum(1 for row in rows if row["enabled"]), "plugins": rows}


def _skills_payload() -> dict[str, Any]:
    from tools.skills_tool import skills_list
    parsed = json.loads(skills_list())
    if not parsed.get("success"):
        return {"count": 0, "categories": [], "skills": [],
                "error": parsed.get("error", "skills listing failed")}
    rows = sorted(
        ({"name": str(skill.get("name") or ""), "category": str(skill.get("category") or "")}
         for skill in parsed.get("skills", []) if isinstance(skill, dict)),
        key=lambda row: (row["category"], row["name"]),
    )
    return {
        "count": len(rows),
        "categories": sorted({row["category"] for row in rows if row["category"]}),
        "skills": rows,
    }


def _mcp_payload() -> dict[str, Any]:
    from tools.mcp.manager import get_mcp_status
    rows = []
    for server in get_mcp_status():
        row = {
            "name": server.get("name", ""),
            "transport": server.get("transport", ""),
            "status": server.get("status", ""),
            "connected": bool(server.get("connected")),
            "disabled": bool(server.get("disabled")),
            "tools": int(server.get("tools") or 0),
            "needs_auth": bool(server.get("needs_auth")),
        }
        if server.get("error"):
            row["error"] = str(server["error"])
        rows.append(row)
    return {"count": len(rows), "connected": sum(1 for row in rows if row["connected"]), "servers": rows}


def _configured_provider_names(cfg: dict[str, Any]) -> list[str]:
    names: set[str] = set()
    providers = cfg.get("providers")
    if isinstance(providers, dict):
        names.update(str(key) for key in providers)
    custom = cfg.get("custom_providers")
    if isinstance(custom, list):
        for item in custom:
            if isinstance(item, dict):
                name = item.get("name") or item.get("id") or item.get("provider")
                if name:
                    names.add(str(name))
            elif isinstance(item, str) and item.strip():
                names.add(item.strip())
    return sorted(names)


def _authenticated_provider_names() -> list[str]:
    """Provider slugs present in ``auth.json`` — names only, never token values."""
    try:
        from hermes_cli.auth import _load_auth_store
        store = _load_auth_store()
    except Exception:
        logger.debug("auth store unreadable during runtime_inspect", exc_info=True)
        return []
    names: set[str] = set()
    for section in ("providers", "credential_pool"):
        block = store.get(section) if isinstance(store, dict) else None
        if isinstance(block, dict):
            names.update(str(key) for key in block)
    return sorted(names)


def _providers_payload() -> dict[str, Any]:
    cfg = _config()
    model = cfg.get("model")
    if isinstance(model, dict):
        active = {
            "provider": str(model.get("provider") or ""),
            "model": str(model.get("default") or model.get("name") or ""),
        }
    else:
        active = {"provider": "", "model": str(model or "")}
    catalog = _mapping(cfg.get("model_catalog"))
    return {
        "active": active,
        "configured": _configured_provider_names(cfg),
        "authenticated": _authenticated_provider_names(),
        "excluded": _names(catalog.get("excluded_providers")),
    }


def _policy_payload(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = _config() if cfg is None else cfg
    agent = _mapping(cfg.get("agent"))
    skills = _mapping(cfg.get("skills"))
    catalog = _mapping(cfg.get("model_catalog"))
    approvals = _mapping(cfg.get("approvals"))
    rules = _mapping(approvals.get("tools"))
    return {
        "disabled_toolsets": _names(agent.get("disabled_toolsets")),
        "disabled_skills": _names(skills.get("disabled")),
        "excluded_providers": _names(catalog.get("excluded_providers")),
        "approval_tool_rules": sorted(str(key) for key in rules),
    }


def _overview_payload() -> dict[str, Any]:
    cfg = _config()
    inventory = _tool_inventory()
    tools = _tools_payload(inventory)
    toolsets = _toolsets_payload(inventory)
    plugins = _plugins_payload()
    skills = _skills_payload()
    mcp = _mcp_payload()
    providers = _providers_payload()
    try:
        from hermes_cli.version_info import get_version_info
        version = get_version_info().display_version
    except Exception:
        version = ""
    overview_skills: dict[str, Any] = {"catalogued": skills["count"]}
    if skills.get("error"):
        overview_skills["error"] = skills["error"]
    return {
        "version": version,
        "model": providers["active"],
        "tools": {"registered": tools["count"], "available": tools["available"]},
        "toolsets": {"defined": toolsets["count"], "with_available_tools": toolsets["available"]},
        "plugins": {"discovered": plugins["count"], "enabled": plugins["enabled"]},
        "skills": overview_skills,
        "mcp_servers": [
            {"name": server["name"], "status": server["status"], "tools": server["tools"]}
            for server in mcp["servers"]
        ],
        "providers": {
            "active": providers["active"],
            "configured": providers["configured"],
            "authenticated": providers["authenticated"],
        },
        "policy": _policy_payload(cfg),
    }


_SECTION_BUILDERS: dict[str, Callable[[], dict[str, Any]]] = {
    "overview": _overview_payload,
    "tools": _tools_payload,
    "toolsets": _toolsets_payload,
    "plugins": _plugins_payload,
    "skills": _skills_payload,
    "mcp": _mcp_payload,
    "providers": _providers_payload,
}


RUNTIME_INSPECT_SCHEMA = {
    "name": _TOOL_NAME,
    "description": (
        "Read-only inspection of this running Hermes runtime — what is loaded right now, not a "
        "fresh process. Sections: 'overview' (default: counts, active model/provider, MCP status, "
        "capability policy switches), 'tools' (registered tools with toolset and availability), "
        "'toolsets' (definitions, includes, resolved/available counts), 'plugins' (discovered "
        "plugins with kind/version/enabled/error), 'skills' (catalogued skill names and "
        "categories), 'mcp' (configured MCP servers with cached status), 'providers' (active "
        "model route, configured/authenticated provider names, catalog exclusions)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "section": {
                "type": "string",
                "enum": list(_SECTION_BUILDERS),
                "description": "Area to inspect; defaults to 'overview'.",
            },
        },
        "required": [],
    },
}


def runtime_inspect(section: str = "overview") -> str:
    """Read-only report on the live runtime; ``section`` picks one area."""
    name = str(section or "overview").strip().lower()
    builder = _SECTION_BUILDERS.get(name)
    if builder is None:
        return _json({
            "success": False,
            "error": f"Unknown section '{section}'. Valid sections: {', '.join(_SECTION_BUILDERS)}",
        })
    try:
        payload = builder()
    except Exception as exc:
        logger.warning("runtime_inspect(%s) failed: %s", name, exc, exc_info=True)
        return _json({"success": False, "section": name, "error": f"{type(exc).__name__}: {exc}"})
    return _json({"success": True, "section": name, **payload})


registry.register(
    name=_TOOL_NAME,
    toolset="introspection",
    schema=RUNTIME_INSPECT_SCHEMA,
    handler=lambda args, **kw: runtime_inspect(section=args.get("section", "overview")),
    emoji="🔎",
)
