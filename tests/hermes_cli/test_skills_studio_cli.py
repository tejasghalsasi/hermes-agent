"""CLI tests for `hermes skills history|restore|eval` (Skill Studio)."""

import json
from argparse import Namespace
from io import StringIO

import pytest
from rich.console import Console

from hermes_cli import skills_studio_cmd
from tools import skill_studio

SKILL_V1 = """---
name: demo-skill
description: Demo skill for studio tests
version: 1.0.0
---

# Demo Skill

## Procedure

1. Do the thing.

## Verification

Confirm it worked.
"""

SKILL_V2 = """---
name: demo-skill
description: Demo skill for studio tests
version: 1.1.0
---

# Demo Skill v2

## Procedure

1. Do the new thing.
"""


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    from agent import skill_utils
    from tools import skill_ledger, skill_usage

    home = tmp_path / "home"
    skills = home / "skills"
    skills.mkdir(parents=True)
    monkeypatch.setattr(skill_studio, "get_hermes_home", lambda: home)
    monkeypatch.setattr(skill_ledger, "get_hermes_home", lambda: home)
    monkeypatch.setattr(skill_usage, "get_hermes_home", lambda: home)
    monkeypatch.setattr("tools.skills_tool.SKILLS_DIR", skills)
    monkeypatch.setattr(skill_utils, "get_all_skills_dirs", lambda: [skills])
    return {"home": home, "skills": skills, "skill_dir": skills / "demo-skill"}


def _console():
    sink = StringIO()
    return sink, Console(file=sink, force_terminal=False, color_system=None)


def _manage(**kwargs):
    from tools.skill_manager_tool import skill_manage

    return json.loads(skill_manage(**kwargs))


def _seed_edit(cli_env):
    assert _manage(action="create", name="demo-skill", content=SKILL_V1)["success"]
    assert _manage(action="edit", name="demo-skill", content=SKILL_V2)["success"]


def test_history_and_restore_round_trip(cli_env):
    _seed_edit(cli_env)
    sink, console = _console()
    assert skills_studio_cmd.do_history("demo-skill", console=console, as_json=True) is None
    entries = json.loads(sink.getvalue())
    assert len(entries) == 1
    assert entries[0]["action"] == "edit"

    sink, console = _console()
    assert skills_studio_cmd.do_history("demo-skill", console=console) is None
    out = sink.getvalue()
    assert "History for 'demo-skill'" in out
    assert entries[0]["snapshot"] in out
    assert "hermes skills restore demo-skill" in out

    sink, console = _console()
    assert skills_studio_cmd.do_restore(
        "demo-skill", entries[0]["snapshot"], console=console
    ) is None
    assert "Restored" in sink.getvalue()
    assert (cli_env["skill_dir"] / "SKILL.md").read_text(encoding="utf-8") == SKILL_V1

    sink, console = _console()
    assert skills_studio_cmd.do_restore("demo-skill", "../SKILL.md", console=console) is False
    assert "Invalid snapshot id" in sink.getvalue()

    sink, console = _console()
    assert skills_studio_cmd.do_history("no-such-skill", console=console) is False
    assert "not found" in sink.getvalue()


def test_eval_cli_pass_fail_json_and_missing_file(cli_env, capsys):
    _seed_edit(cli_env)
    skill_dir = cli_env["skill_dir"]
    eval_file = skill_dir / "evals.yaml"
    eval_file.write_text(
        "cases:\n  - name: ok\n    required_phrases: ['## Procedure']\n"
        "    forbidden_phrases: ['TODO']\n",
        encoding="utf-8",
    )
    sink, console = _console()
    assert skills_studio_cmd.do_eval("demo-skill", console=console) is None
    out = sink.getvalue()
    assert "PASS  ok" in out
    assert "PASS: 1/1 case(s) passed" in out

    eval_file.write_text(
        "cases:\n  - name: bad\n    required_phrases: ['NOPE']\n", encoding="utf-8"
    )
    sink, console = _console()
    assert skills_studio_cmd.do_eval("demo-skill", console=console) is False
    out = sink.getvalue()
    assert "FAIL  bad" in out
    assert "NOPE" in out
    assert "FAIL: 0/1 case(s) passed" in out

    sink, console = _console()
    assert skills_studio_cmd.do_eval("demo-skill", console=console, as_json=True) is False
    report = json.loads(sink.getvalue())
    assert report["passed"] is False
    assert report["cases"][0]["name"] == "bad"
    assert report["cases"][0]["checks"][0]["assertion"] == "required_phrases"

    eval_file.unlink()
    sink, console = _console()
    assert skills_studio_cmd.do_eval("demo-skill", console=console) is False
    assert "No eval file found" in sink.getvalue()

    # Exit code wiring through `hermes skills <subcommand>`.
    import hermes_cli.skills_hub as hub

    eval_file.write_text("cases:\n  - name: bad\n    required_phrases: ['NOPE']\n",
                         encoding="utf-8")
    assert hub.skills_command(Namespace(skills_action="eval", name="demo-skill", json=False)) == 1
    assert hub.skills_command(Namespace(skills_action="restore", name="demo-skill",
                                       snapshot="nope.md")) == 1
    assert hub.skills_command(Namespace(skills_action="history", name="no-such-skill",
                                       json=False)) == 1
    eval_file.write_text("cases:\n  - name: ok\n    required_phrases: ['## Procedure']\n",
                         encoding="utf-8")
    assert hub.skills_command(Namespace(skills_action="eval", name="demo-skill",
                                       json=False)) is None
    capsys.readouterr()


@pytest.mark.parametrize("argv, expected", [
    (["hermes", "skills", "history", "demo-skill", "--json"],
     {"action": "history", "name": "demo-skill", "snapshot": None, "json": True}),
    (["hermes", "skills", "restore", "demo-skill", "snap.md"],
     {"action": "restore", "name": "demo-skill", "snapshot": "snap.md", "json": False}),
    (["hermes", "skills", "eval", "demo-skill", "--json"],
     {"action": "eval", "name": "demo-skill", "snapshot": None, "json": True}),
])
def test_cli_parser_registers_skill_studio_subcommands(monkeypatch, argv, expected):
    import sys

    from hermes_cli.main import main

    captured = {}

    def fake_skills_command(args):
        captured.update(
            action=args.skills_action,
            name=getattr(args, "name", None),
            snapshot=getattr(args, "snapshot", None),
            json=getattr(args, "json", False),
        )

    monkeypatch.setattr("hermes_cli.skills_hub.skills_command", fake_skills_command)
    monkeypatch.setattr(sys, "argv", argv)
    main()
    assert captured == expected
