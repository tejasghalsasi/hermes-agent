"""Trusted-project gate for auto-loaded project context files.

AGENTS.md / CLAUDE.md / .cursorrules / .hermes.md are instructions from
whatever directory a session starts in.  They load only when the project root
(nearest git checkout, else the cwd) is listed in
``security.trusted_projects``.  Trust decisions are managed by
``hermes security trust|untrust|list``.

Entries are expanded (``~``, ``${VAR}``), symlink-resolved for plain paths,
and may use shell-style wildcards (``*``, ``?``, ``[...]``).  A trusted
directory also trusts its descendants (prefix match), so trusting a checkout
covers every subdirectory in it.
"""

from __future__ import annotations

import fnmatch
import json
import os
from pathlib import Path
from typing import Iterable

CONFIG_SECTION = "security"
CONFIG_KEY = "trusted_projects"
_GLOB_CHARS = frozenset("*?[")


def _expand(entry: str) -> str:
    return os.path.expandvars(os.path.expanduser(str(entry).strip()))


def normalize_path(path: str | os.PathLike) -> Path:
    """Absolute, symlink-resolved path (never raises on a missing target)."""
    expanded = _expand(os.fspath(path))
    candidate = Path(expanded)
    if not candidate.is_absolute():
        try:
            from hermes_constants import get_hermes_home

            candidate = get_hermes_home() / candidate
        except Exception:
            candidate = Path.cwd() / candidate
    try:
        return candidate.resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(str(candidate)))


def project_root_for(cwd: str | os.PathLike | None = None) -> Path:
    """Project identity for *cwd*: nearest ancestor containing ``.git``, else *cwd*."""
    start = normalize_path(cwd if cwd is not None else os.getcwd())
    try:
        if start.is_file():
            start = start.parent
    except OSError:
        pass
    current = start
    for parent in (current, *current.parents):
        try:
            if (parent / ".git").exists():
                return parent
        except OSError:
            continue
    return current


def configured_trusted_projects() -> list[str]:
    """Raw ``security.trusted_projects`` entries from the active config."""
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly()
    except Exception:
        return []
    section = config.get(CONFIG_SECTION) if isinstance(config, dict) else None
    raw = section.get(CONFIG_KEY) if isinstance(section, dict) else None
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                raw = parsed
        if not isinstance(raw, list):
            raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [entry.strip() for entry in (str(item) for item in raw) if entry.strip()]


def _entry_matches(anchor: Path, entry: str) -> bool:
    expanded = _expand(entry)
    if not expanded:
        return False
    if any(ch in expanded for ch in _GLOB_CHARS):
        pattern = os.path.normcase(os.path.normpath(expanded))
        target = os.path.normcase(str(anchor))
        return fnmatch.fnmatchcase(target, pattern)
    trusted_root = normalize_path(expanded)
    try:
        return anchor == trusted_root or anchor.is_relative_to(trusted_root)
    except (OSError, ValueError):
        return False


def is_path_trusted(path: Path, entries: Iterable[str] | None = None) -> bool:
    """True when *path* equals/is under a trusted entry or matches a wildcard entry."""
    try:
        anchor = normalize_path(path)
    except (OSError, ValueError):
        return False
    candidates = configured_trusted_projects() if entries is None else [str(e) for e in entries]
    return any(_entry_matches(anchor, entry) for entry in candidates)


def is_project_root_trusted(root: str | os.PathLike) -> bool:
    """True when *root* is trusted (exact, descendant prefix, or wildcard match)."""
    return is_path_trusted(Path(root))


def is_project_trusted(cwd: str | os.PathLike | None = None) -> bool:
    """True when the project containing *cwd* (git root else cwd) is trusted."""
    return is_project_root_trusted(project_root_for(cwd))
