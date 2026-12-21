"""``hermes context`` CLI: parser wiring and ``context_trust`` config management."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from hermes_cli.context_cmd import context_command
from hermes_cli.subcommands.context import build_context_parser


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    _write(root / "AGENTS.md", "Project rule: use Ruff.")
    return root


def _run(action: str | None = None, path: str | None = None) -> int:
    return context_command(argparse.Namespace(context_action=action, path=path))


def test_parser_wires_context_actions():
    seen = []

    def handler(args):
        seen.append(args)

    parser = argparse.ArgumentParser(prog="hermes")
    sub = parser.add_subparsers(dest="command")
    build_context_parser(sub, cmd_context=handler)

    ns = parser.parse_args(["context"])
    assert ns.func is handler and ns.context_action is None
    ns = parser.parse_args(["context", "status"])
    assert ns.func is handler and ns.context_action == "status"
    ns = parser.parse_args(["context", "trust", "/tmp/project"])
    assert ns.func is handler and ns.context_action == "trust" and ns.path == "/tmp/project"
    ns = parser.parse_args(["context", "untrust"])
    assert ns.func is handler and ns.context_action == "untrust" and ns.path is None


def test_trust_then_untrust_updates_config(hermes_home, repo, monkeypatch, capsys):
    from hermes_cli.config import load_config_readonly

    monkeypatch.chdir(repo)

    assert _run("trust") == 0
    out = capsys.readouterr().out
    assert f"Trusted: {repo.resolve()}" in out
    assert "Project trust gate is off" in out
    config = load_config_readonly()
    assert config["context_trust"]["trusted_project_dirs"] == [str(repo.resolve())]
    assert config["context_trust"]["require_trust"] is False

    assert _run("trust") == 0
    assert "Already trusted" in capsys.readouterr().out

    assert _run("untrust") == 0
    assert f"Untrusted: {repo.resolve()}" in capsys.readouterr().out
    assert load_config_readonly()["context_trust"]["trusted_project_dirs"] == []

    assert _run("untrust") == 0
    assert "was not trusted" in capsys.readouterr().out


def test_status_reports_gate_and_project_state(hermes_home, repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)

    assert _run("status") == 0
    out = capsys.readouterr().out
    assert "Gate:             off" in out
    assert f"Current project:  {repo.resolve()}" in out
    assert "AGENTS.md" in out and "context files load (gate off)" in out

    hermes_home.write_config({"context_trust": {"require_trust": True, "trusted_project_dirs": [str(repo)]}})
    assert _run("status") == 0
    out = capsys.readouterr().out
    assert "Gate:             on" in out
    assert "This project:     trusted" in out

    hermes_home.write_config({"context_trust": {"trusted_project_dirs": []}})
    assert _run("status") == 0
    assert "NOT trusted" in capsys.readouterr().out


def test_trust_explicit_path_and_validation(hermes_home, tmp_path, capsys):
    other = tmp_path / "other"
    _write(other / "CLAUDE.md", "Other rule.")

    assert _run("trust", str(other)) == 0
    out = capsys.readouterr().out
    assert f"Trusted: {other.resolve()}" in out
    assert "CLAUDE.md" in out

    missing = tmp_path / "missing"
    assert _run("trust", str(missing)) == 0
    assert "Not a directory" in capsys.readouterr().out

    from hermes_cli.config import load_config_readonly

    assert load_config_readonly()["context_trust"]["trusted_project_dirs"] == [str(other.resolve())]


def test_trust_in_linked_worktree_records_main_root(hermes_home, repo, tmp_path, monkeypatch, capsys):
    from hermes_cli.config import load_config_readonly

    admin = repo / ".git" / "worktrees" / "lane"
    admin.mkdir(parents=True)
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    lane = tmp_path / "lane"
    lane.mkdir()
    (lane / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")

    monkeypatch.chdir(lane)
    assert _run("trust") == 0
    assert f"Trusted: {repo.resolve()}" in capsys.readouterr().out
    assert load_config_readonly()["context_trust"]["trusted_project_dirs"] == [str(repo.resolve())]
