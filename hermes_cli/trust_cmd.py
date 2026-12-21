"""``hermes security trust|untrust|list`` — manage trusted project roots.

Project context files (AGENTS.md, CLAUDE.md, .cursorrules, .hermes.md) load
only for projects listed in ``security.trusted_projects``; see
``agent.project_trust``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from agent import project_trust


def _project_path(raw_path: str | None) -> Path | None:
    if raw_path:
        candidate = Path(raw_path).expanduser()
        if not candidate.is_dir():
            print(f"Not a directory: {candidate}")
            return None
        return project_trust.project_root_for(candidate)
    try:
        return project_trust.project_root_for(Path.cwd())
    except OSError as exc:
        print(f"Cannot resolve the current directory: {exc}")
        return None


def _trusted_entries(config: dict) -> tuple[dict, list[str]]:
    security = config.get("security")
    if not isinstance(security, dict):
        security = {}
        config["security"] = security
    raw = security.get("trusted_projects")
    if isinstance(raw, str):
        raw = [raw]
    entries = [str(e).strip() for e in raw if str(e).strip()] if isinstance(raw, list) else []
    return security, entries


def _cmd_trust(args) -> int:
    root = _project_path(getattr(args, "path", None))
    if root is None:
        return 2
    from hermes_cli.config import load_config, save_config

    config = load_config()
    security, entries = _trusted_entries(config)
    if project_trust.is_path_trusted(root, entries):
        print(f"Already trusted: {root}")
        return 0
    entries.append(str(root))
    security["trusted_projects"] = entries
    save_config(config)
    print(f"Trusted project: {root}")
    print("AGENTS.md, CLAUDE.md, .cursorrules, and .hermes.md in this project will now load.")
    return 0


def _cmd_untrust(args) -> int:
    root = _project_path(getattr(args, "path", None))
    if root is None:
        return 2
    from hermes_cli.config import load_config, save_config

    config = load_config()
    security, entries = _trusted_entries(config)
    kept = [
        e for e in entries
        if any(ch in e for ch in "*?[") or project_trust.normalize_path(e) != root
    ]
    if len(kept) == len(entries):
        if project_trust.is_path_trusted(root, entries):
            print(f"Still trusted by another entry: {root}")
        else:
            print(f"Not trusted: {root}")
        return 0
    security["trusted_projects"] = kept
    save_config(config)
    print(f"Untrusted project: {root}")
    print("Project context files from this project will no longer load.")
    return 0


def _cmd_list(args) -> int:
    entries = project_trust.configured_trusted_projects()
    if getattr(args, "json", False):
        print(json.dumps(entries, indent=2))
        return 0
    if not entries:
        print("No trusted projects. Run `hermes security trust [PATH]` to trust one.")
        return 0
    for entry in entries:
        print(entry)
    return 0


def cmd_security_trust(args: argparse.Namespace) -> int:
    """Dispatch the ``trust`` / ``untrust`` / ``list`` security subcommands."""
    action = getattr(args, "security_command", None)
    if action == "trust":
        return _cmd_trust(args)
    if action == "untrust":
        return _cmd_untrust(args)
    if action in ("list", "ls"):
        return _cmd_list(args)
    print(f"unknown trust action: {action}")
    return 2
