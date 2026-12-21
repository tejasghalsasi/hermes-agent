"""``hermes introspect`` subcommand parser."""

from __future__ import annotations

from hermes_cli.runtime_introspection import SECTIONS
from hermes_cli.subcommands._shared import add_json_flag


def _cmd_introspect(args):
    from hermes_cli.introspect import run_introspect

    return run_introspect(args)


def build_introspect_parser(subparsers) -> None:
    """Attach the ``introspect`` subcommand to ``subparsers``."""
    introspect_parser = subparsers.add_parser(
        "introspect",
        help="Show the live runtime registries (read-only)",
        description="Print a read-only snapshot of the live runtime: version, config paths, "
            "loaded tools, skills, plugins, providers and configured model/fallback routes. "
            "Makes no network calls and writes nothing.",
    )
    introspect_parser.add_argument(
        "sections", nargs="*", metavar="SECTION",
        help=f"Subset of sections to print ({', '.join(SECTIONS)})")
    add_json_flag(introspect_parser, "Print the snapshot as JSON")
    introspect_parser.set_defaults(func=_cmd_introspect)
