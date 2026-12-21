#!/usr/bin/env python3
"""Runtime Introspection Tool - read-only snapshot of the live Hermes registries.

Opt-in toolset ``introspection``: reports loaded tools (names/count), skills, plugins,
providers, model/fallback routes, config paths and version. Shared implementation lives
in :mod:`hermes_cli.runtime_introspection`; no network calls and no writes.
"""

from __future__ import annotations

import json

from hermes_cli.runtime_introspection import collect_runtime_snapshot, normalize_sections
from tools.registry import registry, tool_error


def runtime_introspect_tool(sections=None) -> str:
    """Return the runtime snapshot as a JSON string, optionally limited to *sections*."""
    try:
        selected = normalize_sections(sections)
    except ValueError as exc:
        return tool_error(str(exc))
    snapshot = collect_runtime_snapshot(selected)
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True)


registry.register(
    name="runtime_introspect",
    toolset="introspection",
    schema={
        "name": "runtime_introspect",
        "description": (
            "Read-only snapshot of the live Hermes runtime registries. Reports loaded tools "
            "(names/count), skills, plugins, providers, model/fallback routes, config paths and "
            "version; makes no network calls and writes nothing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sections": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": [
                            "version", "paths", "tools", "skills", "plugins", "providers", "routes",
                        ],
                    },
                    "description": "Optional subset of sections; omit for the full snapshot.",
                },
            },
            "required": [],
        },
    },
    handler=lambda args, **kw: runtime_introspect_tool(sections=args.get("sections")),
    emoji="🧭",
)
