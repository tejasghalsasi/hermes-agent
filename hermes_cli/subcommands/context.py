"""``hermes context`` subcommand parser — project trust for auto-loaded context files."""

from __future__ import annotations

from typing import Callable


def build_context_parser(subparsers, *, cmd_context: Callable) -> None:
    """Attach the ``context`` subcommand to *subparsers*."""
    parser = subparsers.add_parser(
        "context",
        help="Manage project trust for auto-loaded context files (AGENTS.md, CLAUDE.md, ...)",
        description="Inspect and manage the project trust gate for auto-loaded project context files "
                    "(AGENTS.override.md, AGENTS.md, CLAUDE.md, .hermes.md, .cursorrules, "
                    ".cursor/rules/*.mdc, and progressive subdirectory hints).",
    )
    actions = parser.add_subparsers(dest="context_action")

    actions.add_parser(
        "status",
        help="Show the gate state, trusted project roots, and this project's context files",
    )

    trust = actions.add_parser(
        "trust",
        help="Trust a project root so its context files load when the gate is on",
    )
    trust.add_argument(
        "path", nargs="?", default=None,
        help="Project root to trust (default: enclosing git checkout of cwd)",
    )

    untrust = actions.add_parser(
        "untrust",
        help="Revoke project-context trust for a root",
    )
    untrust.add_argument(
        "path", nargs="?", default=None,
        help="Project root to untrust (default: enclosing git checkout of cwd)",
    )

    parser.set_defaults(func=cmd_context)
