"""``hermes introspect`` -- print the read-only runtime snapshot."""

from __future__ import annotations

import json
import sys


def run_introspect(args) -> int:
    """Print the runtime snapshot as human-readable text or JSON; 2 on bad sections."""
    from hermes_cli.runtime_introspection import collect_runtime_snapshot, render_runtime_snapshot

    sections = getattr(args, "sections", None) or None
    try:
        snapshot = collect_runtime_snapshot(sections)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if getattr(args, "json", False):
        print(json.dumps(snapshot, indent=2, sort_keys=True))
    else:
        print(render_runtime_snapshot(snapshot))
    return 0
