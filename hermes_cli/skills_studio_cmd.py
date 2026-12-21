"""CLI handlers for ``hermes skills history | restore | eval`` (Skill Studio)."""

from __future__ import annotations

import json
from typing import Optional

from rich.console import Console

_console = Console()


def _resolve_skill(name: str, console: Console):
    from tools.skill_manager_tool import _find_skill

    found = _find_skill(name)
    if not found:
        console.print(
            f"Skill '{name}' not found in the active profile.", style="red", markup=False
        )
        return None
    return found["path"]


def do_history(
    name: str, console: Optional[Console] = None, as_json: bool = False
):
    """``hermes skills history <name> [--json]`` — list SKILL.md snapshots, newest first."""
    from tools import skill_studio

    c = console or _console
    skill_dir = _resolve_skill(name, c)
    if skill_dir is None:
        return False
    entries = skill_studio.list_snapshots(skill_dir)
    if as_json:
        c.print(
            json.dumps(entries, ensure_ascii=False), markup=False, highlight=False,
            soft_wrap=True,
        )
        return None
    if not entries:
        c.print(
            f"No history for '{name}' yet. Snapshots are recorded when a skill's "
            "SKILL.md is edited.",
            style="dim",
            markup=False,
            soft_wrap=True,
        )
        return None
    count = len(entries)
    c.print(
        f"History for '{name}' ({count} snapshot{'s' if count != 1 else ''}, newest first):",
        markup=False,
        soft_wrap=True,
    )
    for entry in entries:
        when = str(entry.get("ts", "")).replace("T", " ")[:19]
        c.print(
            f"  {entry.get('snapshot', '?')!s:<44}  {when:<19}  "
            f"{int(entry.get('bytes') or 0):>7} B  {entry.get('action', '?')}",
            markup=False,
            soft_wrap=True,
        )
    c.print(
        f"\nRestore a snapshot: hermes skills restore {name} <snapshot>",
        style="dim",
        markup=False,
        soft_wrap=True,
    )
    return None


def do_restore(name: str, snapshot: str, console: Optional[Console] = None):
    """``hermes skills restore <name> <snapshot>`` — atomic restore of SKILL.md."""
    from tools import skill_studio

    c = console or _console
    skill_dir = _resolve_skill(name, c)
    if skill_dir is None:
        return False
    ok, message = skill_studio.restore_snapshot(skill_dir, snapshot)
    c.print(message, style="green" if ok else "red", markup=False, soft_wrap=True)
    return None if ok else False


def do_eval(name: str, console: Optional[Console] = None, as_json: bool = False):
    """``hermes skills eval <name> [--json]`` — run saved deterministic eval cases."""
    from tools import skill_studio

    c = console or _console
    skill_dir = _resolve_skill(name, c)
    if skill_dir is None:
        return False
    try:
        report = skill_studio.run_evals(skill_dir)
    except skill_studio.SkillStudioError as exc:
        c.print(str(exc), style="red", markup=False, soft_wrap=True)
        return False
    if as_json:
        c.print(
            json.dumps(report, ensure_ascii=False),
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
        return None if report["passed"] else False
    for case in report["cases"]:
        status = "PASS" if case["passed"] else "FAIL"
        style = "green" if case["passed"] else "red"
        c.print(f"{status}  {case['name']}", style=style, markup=False, soft_wrap=True)
        for check in case["checks"]:
            if not check["ok"]:
                c.print(
                    f"      {check['assertion']}: {check['detail']}",
                    style="red",
                    markup=False,
                    soft_wrap=True,
                )
    summary = f"{report['cases_passed']}/{report['cases_total']} case(s) passed"
    if report["passed"]:
        c.print(
            f"PASS: {summary} ({report['file']})", style="green", markup=False,
            soft_wrap=True,
        )
        return None
    c.print(
        f"FAIL: {summary} ({report['file']})", style="red", markup=False,
        soft_wrap=True,
    )
    return False
