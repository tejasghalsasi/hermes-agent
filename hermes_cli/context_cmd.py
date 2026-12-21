"""``hermes context status|trust|untrust`` — manage the project trust gate for context files.

The gate is ``context_trust.require_trust`` (default false). Trusted project roots live in
``context_trust.trusted_project_dirs`` in the profile's config.yaml — never in a checkout,
so a repository cannot trust itself.
"""

from __future__ import annotations

import sys
from pathlib import Path

from utils import is_truthy_value


def _section(config: dict) -> dict:
    section = config.get("context_trust")
    if not isinstance(section, dict):
        section = {}
        config["context_trust"] = section
    return section


def _trusted_entries(section: dict) -> list[str]:
    raw = section.get("trusted_project_dirs") or []
    if isinstance(raw, (str, Path)):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(entry) for entry in raw if isinstance(entry, (str, Path)) and str(entry).strip()]


def _entry_matches(entry: str, root: Path) -> bool:
    """True when a stored entry resolves to *root* (same project identity or same path)."""
    from agent.context_trust import project_identity

    try:
        if Path(entry).expanduser().resolve() == root:
            return True
    except (OSError, RuntimeError, ValueError):
        pass
    try:
        return project_identity(Path(entry).expanduser()) == root
    except (OSError, RuntimeError, ValueError):
        return False


def _project_files(root: Path) -> list[str]:
    """Labels of the non-empty project context files discovered under *root*."""
    try:
        from agent.prompt_builder import discover_context_files

        return [
            label
            for _kind, label, _path, content in discover_context_files(root)
            if content
        ]
    except Exception:
        return []


def _resolve_target(raw_path: str | None) -> Path | None:
    from agent.context_trust import project_identity

    if raw_path:
        path = Path(raw_path).expanduser()
        if not path.is_dir():
            print(f"Not a directory: {path}")
            return None
    else:
        path = Path.cwd()
    return project_identity(path)


def _status() -> int:
    from agent.context_trust import is_project_trusted, project_identity
    from hermes_cli.config import load_config_readonly

    config = load_config_readonly()
    section = config.get("context_trust") if isinstance(config, dict) else None
    section = section if isinstance(section, dict) else {}
    gate_on = is_truthy_value(section.get("require_trust"))
    entries = _trusted_entries(section)
    root = project_identity(Path.cwd())
    files = _project_files(root)

    print("Project context trust gate")
    print(f"  Gate:             {'on' if gate_on else 'off'} (context_trust.require_trust)")
    print(f"  Trusted projects: {len(entries)}")
    for entry in entries:
        print(f"    - {entry}")
    print(f"  Current project:  {root}")
    if files:
        shown = ", ".join(files[:8]) + ("..." if len(files) > 8 else "")
        print(f"  Context files:    {shown}")
    else:
        print("  Context files:    none found")
    if gate_on:
        state = "trusted" if is_project_trusted(Path.cwd()) else "NOT trusted — project context files will not load"
        print(f"  This project:     {state}")
    else:
        print("  This project:     context files load (gate off)")
    print("  Repo-local skills use `hermes skills trust` separately.")
    return 0


def _set_trust(action: str, raw_path: str | None) -> int:
    from hermes_cli.config import load_config, save_config

    root = _resolve_target(raw_path)
    if root is None:
        return 0

    config = load_config()
    section = _section(config)
    entries = _trusted_entries(section)

    if action == "untrust":
        kept = [entry for entry in entries if not _entry_matches(entry, root)]
        if len(kept) == len(entries):
            print(f"{root} was not trusted.")
            return 0
        section["trusted_project_dirs"] = kept
        save_config(config)
        print(f"Untrusted: {root}")
        print("Project context files from this repo will not load while context_trust.require_trust is on.")
        return 0

    if any(_entry_matches(entry, root) for entry in entries):
        print(f"Already trusted: {root}")
    else:
        entries.append(str(root))
        section["trusted_project_dirs"] = entries
        save_config(config)
        print(f"Trusted: {root}")

    files = _project_files(root)
    if files:
        shown = ", ".join(files[:8]) + ("..." if len(files) > 8 else "")
        print(f"{len(files)} project context file(s) found here ({shown}).")
    else:
        print("No project context files found here yet (AGENTS.md, CLAUDE.md, .hermes.md, .cursorrules).")
    if not is_truthy_value(section.get("require_trust")):
        print("Project trust gate is off (context_trust.require_trust: false) — context files currently load "
              "from any directory.")
        print("Turn it on with: hermes config set context_trust.require_trust true")
    print("Repo-local skills use `hermes skills trust` separately.")
    return 0


def context_command(args) -> int:
    """Entry point for ``hermes context`` (``status`` is the default action)."""
    action = getattr(args, "context_action", None) or "status"
    if action == "status":
        return _status()
    if action in ("trust", "untrust"):
        return _set_trust(action, getattr(args, "path", None))
    print(f"Unknown context action: {action}", file=sys.stderr)
    return 2
