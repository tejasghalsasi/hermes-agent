"""``hermes references`` subcommand parser."""

from __future__ import annotations

from typing import Callable

from hermes_cli.subcommands._shared import add_json_flag


def build_references_parser(subparsers, *, cmd_references: Callable) -> None:
    """Attach the ``references`` subcommand to ``subparsers``."""
    references_parser = subparsers.add_parser(
        "references",
        help="Manage named references (external dirs and cached remote git repositories)",
        description=(
            "Named references give a session read access to a local directory or a cached remote Git "
            "repository under a short alias. Configure them in config.yaml under `references:` or with "
            "this command, then attach one with `@ref:<alias>`."
        ),
    )
    sub = references_parser.add_subparsers(dest="references_action")

    p_list = sub.add_parser("list", aliases=["ls"], help="List configured references")
    add_json_flag(p_list, "Output JSON instead of a table")

    p_add = sub.add_parser("add", help="Add a named reference")
    p_add.add_argument("alias", help="Reference alias (used as @ref:<alias>)")
    source = p_add.add_mutually_exclusive_group(required=True)
    source.add_argument("--path", default=None,
                        help="Local directory (a relative path resolves from the current directory)")
    source.add_argument("--repository", default=None,
                        help="Remote Git repository (owner/repo, URL, or host/path)")
    p_add.add_argument("--branch", default=None, help="Branch to check out (only with --repository)")
    p_add.add_argument("--description", default="", help="Guidance describing when to use this reference")
    p_add.add_argument("--hidden", action="store_true", help="Hide from interactive @-completions")
    p_add.add_argument("--force", action="store_true", help="Replace an existing reference")

    p_remove = sub.add_parser("remove", aliases=["rm"], help="Remove a named reference")
    p_remove.add_argument("alias", help="Reference alias")

    p_show = sub.add_parser("show", help="Show a reference and its resolved path")
    p_show.add_argument("alias", help="Reference alias")
    add_json_flag(p_show, "Output JSON instead of text")

    p_sync = sub.add_parser("sync", help="Clone or refresh remote Git references")
    p_sync.add_argument("alias", nargs="?", default=None, help="Specific alias (default: all)")
    p_sync.add_argument("--timeout", type=int, default=120,
                        help="Git command timeout in seconds (default: 120)")
    add_json_flag(p_sync, "Output JSON instead of text")

    references_parser.set_defaults(func=cmd_references, _references_parser=references_parser)
