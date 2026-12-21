"""Project trust gate for auto-loaded project context files.

Project context files (``AGENTS.override.md`` / ``AGENTS.md``, ``CLAUDE.md``,
``.hermes.md`` / ``HERMES.md``, ``.cursorrules`` / ``.cursor/rules/*.mdc``, and the
per-directory hints loaded on tool calls) arrive with a checkout and become part of the
session's instructions.  Hermes loads them from any working directory by default, guarded
only by the prompt-injection scanner.

With ``context_trust.require_trust: true`` they load only from project roots the operator
trusted in ``context_trust.trusted_project_dirs`` (managed by ``hermes context trust`` /
``untrust``).  Trust lives in ``config.yaml`` under ``HERMES_HOME``, which a repository
cannot write.

Trust is keyed on the project identity: the resolved project root (nearest ancestor with
``.git``, else the directory itself).  A linked git worktree (``.git`` file + ``commondir``)
maps to its repository's main worktree root, so one entry covers every worktree of that
repository; a nested clone or submodule has its own git dir and stays a separate identity.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from utils import is_truthy_value

logger = logging.getLogger(__name__)

_CONFIG_SECTION = "context_trust"
_MAX_WALK = 64


def _walk_up(start: Path):
    cur = start
    for _ in range(_MAX_WALK):
        yield cur
        parent = cur.parent
        if parent == cur:
            return
        cur = parent


def find_project_root(start: Path | str) -> Path | None:
    """Nearest ancestor (or *start*) containing ``.git`` (dir or file), resolved; else None."""
    try:
        cur = Path(start).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    try:
        for directory in _walk_up(cur):
            if (directory / ".git").exists():
                return directory
    except OSError:
        return None
    return None


def _git_common_dir(root: Path) -> Path | None:
    """The repository's common git dir, read from disk (no git process)."""
    dot = root / ".git"
    try:
        if dot.is_dir():
            gitdir = dot
        elif dot.is_file():
            text = dot.read_text(encoding="utf-8-sig").strip()
            if not text.startswith("gitdir:"):
                return None
            gitdir = root / text[len("gitdir:"):].strip()  # an absolute target replaces root
        else:
            return None
        common = gitdir / "commondir"
        if common.is_file():
            gitdir = gitdir / common.read_text(encoding="utf-8-sig").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return Path(os.path.normpath(gitdir))


def project_identity(start: Path | str) -> Path:
    """Stable trust identity for a working directory.

    The resolved project root; a linked git worktree maps to its repository's main
    worktree root so one trust entry covers every worktree of the same repository.  A
    nested clone, submodule or independent git dir remains its own identity; a directory
    that is not in a git checkout is its own identity.
    """
    try:
        start_path = Path(start).expanduser()
        root = find_project_root(start_path)
        if root is None:
            return start_path.resolve()
        common = _git_common_dir(root)
        if common is not None and common.name == ".git":
            return common.parent.resolve()
        return root.resolve()
    except (OSError, RuntimeError, ValueError):
        try:
            return Path(start).expanduser().resolve()
        except (OSError, RuntimeError, ValueError):
            return Path(start)


def _config_section() -> dict:
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly()
    except Exception as exc:
        logger.debug("Could not read context_trust config: %s", exc)
        return {}
    section = config.get(_CONFIG_SECTION) if isinstance(config, dict) else None
    return section if isinstance(section, dict) else {}


def require_trust() -> bool:
    """True when ``context_trust.require_trust`` is on (default off = historical behavior)."""
    return is_truthy_value(_config_section().get("require_trust"))


def _entry_identity(entry: object) -> Path | None:
    if not isinstance(entry, (str, Path)):
        return None
    text = str(entry).strip()
    if not text:
        return None
    try:
        return project_identity(Path(text).expanduser())
    except (OSError, RuntimeError, ValueError):
        return None


def trusted_project_dirs() -> list[Path]:
    """Resolved trust identities from ``context_trust.trusted_project_dirs``."""
    raw = _config_section().get("trusted_project_dirs") or []
    if isinstance(raw, (str, Path)):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    identities: list[Path] = []
    for entry in raw:
        identity = _entry_identity(entry)
        if identity is not None and identity not in identities:
            identities.append(identity)
    return identities


def is_project_trusted(cwd_path: Path | str) -> bool:
    """True when project context files from *cwd_path* may load.

    Always True when the gate is off (the default).  When the gate is on, the working
    directory's project identity must be listed in ``context_trust.trusted_project_dirs``;
    identity or trust-list failures fail closed.  An unreadable config is treated as the
    default (gate off), matching every other read-only config lookup in the prompt builder.
    """
    if not require_trust():
        return True
    try:
        identity = project_identity(cwd_path)
        return identity in trusted_project_dirs()
    except Exception as exc:
        logger.debug("Could not evaluate project trust for %s: %s", cwd_path, exc)
        return False


__all__ = [
    "find_project_root",
    "is_project_trusted",
    "project_identity",
    "require_trust",
    "trusted_project_dirs",
]
