"""Context-file digest for the gateway agent cache signature (#179375).

A cached AIAgent keeps the system prompt it was built with, so editing SOUL.md or a project
context file must both rebuild that agent and ask the session's stored prompt to refresh on
the next turn. The digest reads the same files the system-prompt builder reads and hashes
their bytes, so same-size or same-mtime edits still invalidate the cache.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional


def context_files_digest(
    *,
    cwd: Optional[str] = None,
    home_override: Optional[Path] = None,
    include_project: bool = True,
    include_soul: bool = True,
) -> str:
    """Digest of SOUL.md and the highest-priority non-empty project context files.

    Returns ``""`` when no context file is readable, preserving the historical empty cache
    component for sessions without any context files. The gateway folds this into its
    agent-cache signature and uses changes to request a stored-prompt refresh.
    """
    from agent import prompt_builder as pb

    digest = hashlib.sha256()
    found = False

    def _feed(label: str, path: Path, content: Optional[str]) -> None:
        nonlocal found
        if content is None:
            return
        found = True
        digest.update(f"{label}\0{path}\0{content}\0".encode("utf-8", "surrogatepass"))

    if include_soul:
        soul_path = (Path(home_override) if home_override is not None else pb.get_hermes_home()) / "SOUL.md"
        _feed("SOUL.md", soul_path, pb._read_context_file(soul_path))
    if include_project:
        cwd_path = pb._context_cwd_path(cwd)
        if cwd_path is not None and not pb._project_context_suppressed(cwd, cwd_path, False):
            for group in (
                pb._hermes_md_candidates(cwd_path),
                pb._agents_md_candidates(cwd_path),
                pb._claude_md_candidates(cwd_path),
                pb._cursorrules_candidates(cwd_path),
            ):
                if any(content for _, _, content in group):
                    for label, path, content in group:
                        _feed(label, path, content)
                    break
    return digest.hexdigest()[:16] if found else ""
