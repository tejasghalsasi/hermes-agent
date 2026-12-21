"""``hermes formatter`` CLI subcommand: list / which / run.

Configuration lives in ``config.yaml``::

    formatters:
      ruff: {}
      prettier:
        command: ["npx", "prettier", "--write", "{file}"]
        extensions: [".ts", ".tsx", ".json"]
        environment: {NODE_ENV: production}

Configured formatters also run automatically after file-tool writes on the host.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from typing import Any

_STATUS_MARKERS = {"installed": "installed", "missing": "missing"}


def register_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Attach the ``hermes formatter`` subcommand tree to the main parser."""
    parser = subparsers.add_parser(
        "formatter",
        aliases=["formatters", "fmt"],
        help="List and run configured code formatters",
        description="Inspect the config-driven formatter registry (formatters: in config.yaml) "
            "and run the formatter matching a file. Configured formatters also run automatically "
            "after write_file/patch on the host.",
    )
    sub = parser.add_subparsers(dest="formatter_command")

    p_list = sub.add_parser("list", aliases=["ls"], help="List configured formatters and built-in presets")
    p_list.add_argument("--json", action="store_true", dest="json", help="Emit machine-readable JSON")

    p_which = sub.add_parser("which", help="Show which formatter would handle a path")
    p_which.add_argument("path", help="File path (matched by extension)")
    p_which.add_argument("--json", action="store_true", dest="json", help="Emit machine-readable JSON")

    p_run = sub.add_parser("run", aliases=["format"], help="Run the matching formatter on one or more files")
    p_run.add_argument("paths", nargs="+", help="Files to format")
    p_run.add_argument("--json", action="store_true", dest="json", help="Emit machine-readable JSON")

    parser.set_defaults(func=run_formatter_command)


def run_formatter_command(args: argparse.Namespace) -> int:
    """Top-level dispatcher for ``hermes formatter <subcommand>``."""
    sub = getattr(args, "formatter_command", None) or "list"
    if sub in ("ls",):
        sub = "list"
    handlers = {"list": _cmd_list, "which": _cmd_which, "run": _cmd_run, "format": _cmd_run}
    handler = handlers.get(sub)
    if handler is None:
        sys.stderr.write(f"unknown formatter subcommand: {sub}\n")
        return 2
    try:
        return handler(args)
    except KeyboardInterrupt:
        return 130


def _builtin_rows(active_names: set[str]) -> list[dict[str, Any]]:
    from agent.formatters import BUILTIN_FORMATTERS

    rows = []
    for name, spec in BUILTIN_FORMATTERS.items():
        if name in active_names:
            continue
        command = spec["command"]
        rows.append({
            "name": name,
            "command": " ".join(shlex.quote(tok) for tok in command),
            "extensions": list(spec["extensions"]),
        })
    return rows


def _cmd_list(args: argparse.Namespace) -> int:
    from agent.formatters import load_formatters

    formatters = load_formatters()
    configured: list[dict[str, Any]] = [{
        "name": f.name,
        "command": f.display_command(),
        "extensions": list(f.extensions),
        "builtin": f.builtin,
        "binary": f.binary,
        "available": f.available,
        "environment": dict(f.environment),
        "timeout": f.timeout,
    } for f in formatters]
    builtins = _builtin_rows({f.name for f in formatters})
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps({"formatters": configured, "builtins": builtins}, indent=2) + "\n")
        return 0
    if configured:
        sys.stdout.write(f"Configured formatters ({len(configured)}):\n")
        for row in configured:
            extensions = " ".join(str(ext) for ext in row["extensions"])
            state = _STATUS_MARKERS["installed" if row["available"] else "missing"]
            suffix = "" if row["available"] else f" — binary '{row['binary']}' not found"
            sys.stdout.write(f"  {row['name']:<16} {extensions:<28} {row['command']}  [{state}{suffix}]\n")
    else:
        sys.stdout.write("No formatters configured. Enable one under `formatters:` in config.yaml, "
                         "e.g. `formatters: {ruff: {}}`.\n")
    if builtins:
        sys.stdout.write("\nBuilt-in presets (opt in by name under `formatters:`):\n")
        for row in builtins:
            extensions = " ".join(str(ext) for ext in row["extensions"])
            sys.stdout.write(f"  {row['name']:<16} {extensions:<28} {row['command']}\n")
    return 0


def _cmd_which(args: argparse.Namespace) -> int:
    from agent.formatters import load_formatters, resolve_formatter

    formatter = resolve_formatter(args.path, load_formatters())
    if getattr(args, "json", False):
        payload = None if formatter is None else {
            "name": formatter.name,
            "command": formatter.display_command(),
            "extensions": list(formatter.extensions),
            "binary": formatter.binary,
            "available": formatter.available,
        }
        sys.stdout.write(json.dumps({"path": args.path, "formatter": payload}, indent=2) + "\n")
        return 0 if formatter is not None else 1
    if formatter is None:
        sys.stdout.write(f"no formatter configured for {args.path}\n")
        return 1
    state = "" if formatter.available else f" (binary '{formatter.binary}' not found)"
    sys.stdout.write(f"{formatter.name}: {formatter.display_command()}{state}\n")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    from agent.formatters import format_file, load_formatters

    registry = load_formatters()
    results: list[dict[str, Any]] = []
    failed = False
    for path in args.paths:
        result = format_file(path, formatters=registry)
        ok = result.success and not result.skipped
        if not ok:
            failed = True
        entry = {"path": path, **result.to_dict(), "ok": ok}
        results.append(entry)
        if getattr(args, "json", False):
            continue
        if result.formatter is None or result.skipped:
            sys.stdout.write(f"{path}: skipped — {result.message}\n")
        elif not result.success:
            detail = f" ({result.output})" if result.output else ""
            sys.stdout.write(f"{path}: FAILED — {result.message}{detail}\n")
        elif result.changed:
            sys.stdout.write(f"{path}: formatted by {result.formatter}\n")
        else:
            sys.stdout.write(f"{path}: unchanged ({result.formatter})\n")
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps({"results": results}, indent=2) + "\n")
    return 1 if failed else 0
