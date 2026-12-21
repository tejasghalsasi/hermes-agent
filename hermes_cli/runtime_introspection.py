"""Read-only, deterministic runtime introspection for Hermes.

Collects what the running installation currently has registered: version provenance,
config paths, the live tool registry, installed skills, plugins, provider profiles and
the configured model/fallback routes. No network calls and no writes -- the snapshot is
built from in-process registries, filesystem manifests and config reads only.

Shared by ``hermes introspect`` and the opt-in ``runtime_introspect`` agent tool.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

SNAPSHOT_SCHEMA = 1
SECTIONS: tuple[str, ...] = ("version", "paths", "tools", "skills", "plugins", "providers", "routes")


def _version_section() -> dict[str, Any]:
    from hermes_cli.version_info import get_version_info

    info = get_version_info()
    return {
        "base_version": info.base_version,
        "derived_version": info.derived_version,
        "display_version": info.display_version,
        "commit": info.commit,
        "branch": info.branch,
        "dirty": info.dirty,
        "source": info.source,
    }


def _paths_section() -> dict[str, Any]:
    from hermes_constants import get_config_path, get_env_path, get_hermes_home, get_skills_dir

    home = get_hermes_home()
    return {
        "home": str(home),
        "config": str(get_config_path()),
        "env": str(get_env_path()),
        "skills": str(get_skills_dir()),
        "plugins": str(Path(home) / "plugins"),
    }


def _tools_section() -> dict[str, Any]:
    from tools.registry import discover_builtin_tools, registry

    discover_builtin_tools()
    entries = registry.get_all_entries()
    names = sorted(entry.name for entry in entries)
    by_toolset: dict[str, int] = {}
    for entry in entries:
        by_toolset[entry.toolset] = by_toolset.get(entry.toolset, 0) + 1
    return {
        "count": len(names),
        "names": names,
        "toolsets": {name: by_toolset[name] for name in sorted(by_toolset)},
    }


def _skills_section() -> dict[str, Any]:
    from tools.skills_tool import find_all_skills

    rows = find_all_skills()
    names = sorted(str(row.get("name", "")) for row in rows if row.get("name"))
    categories = sorted({str(row["category"]) for row in rows if row.get("category")})
    return {"count": len(names), "names": names, "categories": categories}


def _plugins_from_manager() -> list[str] | None:
    """Plugin names from the live manager, or None when it has not discovered yet."""
    from hermes_cli.plugins import get_plugin_manager

    manager = get_plugin_manager()
    if not getattr(manager, "_discovered", False):
        return None
    rows = manager.list_plugins()
    return sorted(str(row.get("key") or row.get("name") or "") for row in rows)


def _plugins_from_manifests() -> list[str]:
    """Manifest-only plugin scan: reads plugin.yaml/plugin.json, imports no plugin code."""
    from hermes_cli.plugins_discovery import (
        collect_directory_manifests,
        discover_entrypoint_manifests,
        resolve_manifest_winners,
    )
    from hermes_cli.plugins_manifest import manifest_key

    winners = resolve_manifest_winners(collect_directory_manifests())
    for manifest in discover_entrypoint_manifests():
        winners.setdefault(manifest_key(manifest), manifest)
    return sorted(winners)


def _plugins_section() -> dict[str, Any]:
    loaded_names = _plugins_from_manager()
    if loaded_names is not None:
        return {"count": len(loaded_names), "names": loaded_names, "loaded": True}
    names = _plugins_from_manifests()
    return {"count": len(names), "names": names, "loaded": False}


def _providers_section() -> dict[str, Any]:
    from providers import list_providers

    names = sorted(str(getattr(profile, "name", "") or "") for profile in list_providers())
    names = [name for name in names if name]
    return {"count": len(names), "names": names}


def _clean_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _routes_section() -> dict[str, Any]:
    from hermes_cli.config import load_config_readonly

    config = load_config_readonly() or {}
    model_cfg = config.get("model")
    model = provider = ""
    if isinstance(model_cfg, dict):
        model = _clean_str(model_cfg.get("default") or model_cfg.get("name"))
        provider = _clean_str(model_cfg.get("provider"))
    else:
        model = _clean_str(model_cfg)

    raw_fallbacks = config.get("fallback_model")
    items = raw_fallbacks if isinstance(raw_fallbacks, list) else [raw_fallbacks]
    fallbacks: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        entry_provider = _clean_str(item.get("provider"))
        entry_model = _clean_str(item.get("model"))
        if entry_provider or entry_model:
            fallbacks.append({"provider": entry_provider, "model": entry_model})

    custom = config.get("custom_providers")
    custom_names = sorted(str(name) for name in custom) if isinstance(custom, dict) else []
    return {
        "model": model or None,
        "provider": provider or None,
        "fallbacks": fallbacks,
        "custom_providers": custom_names,
    }


_BUILDERS: dict[str, Callable[[], dict[str, Any]]] = {
    "version": _version_section,
    "paths": _paths_section,
    "tools": _tools_section,
    "skills": _skills_section,
    "plugins": _plugins_section,
    "providers": _providers_section,
    "routes": _routes_section,
}


def normalize_sections(sections: Iterable[str] | str | None) -> tuple[str, ...]:
    """Validate a section selection, raising ``ValueError`` for unknown names."""
    if not sections:
        return SECTIONS
    if isinstance(sections, str):
        parts = sections.replace(",", " ").split()
    else:
        parts = [str(section) for section in sections]
    requested: list[str] = []
    unknown: list[str] = []
    for part in parts:
        name = part.strip().lower()
        if not name:
            continue
        if name not in _BUILDERS:
            unknown.append(name)
        elif name not in requested:
            requested.append(name)
    if unknown:
        valid = ", ".join(SECTIONS)
        raise ValueError(f"unknown section(s): {', '.join(sorted(set(unknown)))}; valid: {valid}")
    return tuple(requested) or SECTIONS


def collect_runtime_snapshot(
    sections: Iterable[str] | str | None = None,
) -> dict[str, Any]:
    """Return the read-only runtime snapshot, optionally limited to *sections*."""
    selected = set(normalize_sections(sections))
    snapshot: dict[str, Any] = {"schema": SNAPSHOT_SCHEMA}
    for name in SECTIONS:
        if name in selected:
            snapshot[name] = _BUILDERS[name]()
    return snapshot


def _joined(names: Iterable[str]) -> str:
    values = [name for name in names if name]
    return ", ".join(values) if values else "(none)"


def render_runtime_snapshot(snapshot: Mapping[str, Any]) -> str:
    """Deterministic human-readable rendering of a snapshot (lists are pre-sorted)."""
    lines = ["Hermes runtime introspection"]
    version = snapshot.get("version")
    if isinstance(version, Mapping):
        lines.append(
            f"version: {version.get('display_version')} (commit {version.get('commit') or 'unknown'}, "
            f"branch {version.get('branch') or 'unknown'}, source {version.get('source')}"
            f"{', dirty' if version.get('dirty') else ''})"
        )
    paths = snapshot.get("paths")
    if isinstance(paths, Mapping):
        lines.append("paths:")
        lines.extend(
            f"  {key}: {paths[key]}"
            for key in ("home", "config", "env", "skills", "plugins")
            if key in paths
        )
    for label in ("tools", "skills", "plugins", "providers"):
        section = snapshot.get(label)
        if not isinstance(section, Mapping):
            continue
        state = ""
        if label == "plugins":
            state = ", loaded" if section.get("loaded") else ", manifests"
        count = section.get("count", 0)
        lines.append(f"{label} ({count}{state}): {_joined(section.get('names', []))}")
        if label == "tools" and section.get("toolsets"):
            toolsets = section["toolsets"]
            rendered = ", ".join(f"{name}={toolsets[name]}" for name in sorted(toolsets))
            lines.append(f"  toolsets: {rendered}")
        if label == "skills" and section.get("categories"):
            lines.append(f"  categories: {_joined(section['categories'])}")
    routes = snapshot.get("routes")
    if isinstance(routes, Mapping):
        lines.append("routes:")
        provider = routes.get("provider")
        lines.append(
            f"  model: {provider + '/' if provider else ''}{routes.get('model') or '(not set)'}"
        )
        fallbacks = routes.get("fallbacks") or []
        rendered = ", ".join(
            f"{entry.get('provider') or '?'}/{entry.get('model') or '?'}" for entry in fallbacks
        )
        lines.append(f"  fallbacks: {rendered or '(none)'}")
        if routes.get("custom_providers"):
            lines.append(f"  custom_providers: {_joined(routes['custom_providers'])}")
    return "\n".join(lines)
