"""Trusted-project gate: context loading, matching rules, and CLI persistence."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import pytest

from agent import project_trust
from agent.context_file_sources import list_context_file_sources, render_context_file_lines
from agent.prompt_builder import build_context_files_prompt
from agent.subdirectory_hints import SubdirectoryHintTracker
from hermes_cli.subcommands.security import build_security_parser
from hermes_cli.trust_cmd import cmd_security_trust

pytestmark = pytest.mark.real_project_trust


def _config_path() -> Path:
    return Path(os.environ["HERMES_HOME"]) / "config.yaml"


def _set_trusted(entries: list[str]) -> None:
    """Rewrite the isolated HERMES_HOME config with a trusted_projects list."""
    lines = ["security:", "  trusted_projects:"]
    lines.extend(f"    - {json.dumps(str(entry))}" for entry in entries)
    _config_path().write_text("\n".join(lines) + "\n", encoding="utf-8")


def _security_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    build_security_parser(sub, cmd_security=lambda _a: None)
    return parser


def _run_security(argv: list[str]) -> int:
    args = _security_parser().parse_args(["security", *argv])
    return cmd_security_trust(args)


class TestGateEnforcement:
    def test_trusted_project_loads_agents_md(self, tmp_path):
        project = tmp_path / "trusted"
        project.mkdir()
        (project / "AGENTS.md").write_text("TRUSTED-RULES", encoding="utf-8")
        _set_trusted([str(project)])

        result = build_context_files_prompt(cwd=str(project), skip_soul=True)
        assert "TRUSTED-RULES" in result

    @pytest.mark.parametrize(
        "filename, content",
        [
            ("AGENTS.md", "UNTRUSTED-AGENTS"),
            ("CLAUDE.md", "UNTRUSTED-CLAUDE"),
            (".cursorrules", "UNTRUSTED-CURSOR"),
            (".hermes.md", "UNTRUSTED-HERMES"),
        ],
    )
    def test_untrusted_project_skips_context_and_shows_notice(self, tmp_path, filename, content):
        project = tmp_path / "untrusted"
        project.mkdir()
        (project / filename).write_text(content, encoding="utf-8")
        _set_trusted([])

        result = build_context_files_prompt(cwd=str(project), skip_soul=True)
        assert content not in result
        assert "not trusted" in result
        assert f"hermes security trust {project.resolve()}" in result

    def test_untrusted_still_loads_global_soul(self, tmp_path):
        project = tmp_path / "untrusted"
        project.mkdir()
        (project / "AGENTS.md").write_text("UNTRUSTED-RULES", encoding="utf-8")
        home = tmp_path / "home"
        home.mkdir()
        (home / "SOUL.md").write_text("GLOBAL-SOUL", encoding="utf-8")
        _set_trusted([])

        result = build_context_files_prompt(cwd=str(project), home_override=home)
        assert "UNTRUSTED-RULES" not in result
        assert "GLOBAL-SOUL" in result
        assert "not trusted" in result

    def test_untrusted_git_repo_blocks_chain_from_subdir(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        (repo / "AGENTS.md").write_text("REPO-ROOT-RULES", encoding="utf-8")
        sub = repo / "pkg"
        sub.mkdir()
        (sub / "AGENTS.md").write_text("SUB-RULES", encoding="utf-8")
        _set_trusted([])

        result = build_context_files_prompt(cwd=str(sub), skip_soul=True)
        assert "REPO-ROOT-RULES" not in result and "SUB-RULES" not in result
        assert "not trusted" in result

    def test_trusted_git_root_loads_subdir_chain(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".git").mkdir()
        (repo / "AGENTS.md").write_text("REPO-ROOT-RULES", encoding="utf-8")
        sub = repo / "pkg"
        sub.mkdir()
        _set_trusted([str(repo)])

        result = build_context_files_prompt(cwd=str(sub), skip_soul=True)
        assert "REPO-ROOT-RULES" in result

    def test_subdirectory_hints_blocked_untrusted_and_allowed_trusted(self, tmp_path):
        project = tmp_path / "repo"
        project.mkdir()
        (project / ".git").mkdir()
        sub = project / "backend"
        sub.mkdir()
        (sub / "AGENTS.md").write_text("BACKEND-RULES", encoding="utf-8")

        _set_trusted([])
        tracker = SubdirectoryHintTracker(str(project))
        assert tracker.check_tool_call("read_file", {"path": str(sub / "main.py")}) is None

        _set_trusted([str(project)])
        trusted_tracker = SubdirectoryHintTracker(str(project))
        hints = trusted_tracker.check_tool_call("read_file", {"path": str(sub / "main.py")})
        assert hints is not None and "BACKEND-RULES" in hints

    def test_context_manifest_marks_untrusted(self, tmp_path):
        project = tmp_path / "repo"
        project.mkdir()
        (project / "AGENTS.md").write_text("RULES", encoding="utf-8")
        _set_trusted([])

        sources = list_context_file_sources(cwd=str(project), skip_soul=True)
        entry = next(s for s in sources if s["label"] == "AGENTS.md")
        assert entry["status"] == "untrusted" and entry["loaded"] is False
        lines = render_context_file_lines(sources)
        assert any("not trusted" in line for line in lines)


class TestTrustMatching:
    def test_prefix_match_trusts_descendant_project(self, tmp_path):
        parent = tmp_path / "work"
        child = parent / "app"
        child.mkdir(parents=True)
        (child / "AGENTS.md").write_text("CHILD-RULES", encoding="utf-8")
        _set_trusted([str(parent)])

        assert "CHILD-RULES" in build_context_files_prompt(cwd=str(child), skip_soul=True)

    def test_prefix_match_is_path_component_aware(self, tmp_path):
        trusted = tmp_path / "work"
        sibling = tmp_path / "work-evil"
        trusted.mkdir()
        sibling.mkdir()
        (sibling / "AGENTS.md").write_text("EVIL-RULES", encoding="utf-8")
        _set_trusted([str(trusted)])

        result = build_context_files_prompt(cwd=str(sibling), skip_soul=True)
        assert "EVIL-RULES" not in result

    def test_wildcard_entry_matches_project_path(self, tmp_path):
        work = tmp_path / "work"
        app = work / "app"
        other = tmp_path / "other"
        app.mkdir(parents=True)
        other.mkdir()
        (app / "AGENTS.md").write_text("WILD-RULES", encoding="utf-8")
        (other / "AGENTS.md").write_text("OTHER-RULES", encoding="utf-8")
        _set_trusted([str(work / "*")])

        assert "WILD-RULES" in build_context_files_prompt(cwd=str(app), skip_soul=True)
        assert "OTHER-RULES" not in build_context_files_prompt(cwd=str(other), skip_soul=True)

    def test_symlinked_cwd_and_entry_normalize(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir()
        (real / "AGENTS.md").write_text("REAL-RULES", encoding="utf-8")
        link = tmp_path / "link"
        try:
            link.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks unavailable")

        _set_trusted([str(real)])
        assert "REAL-RULES" in build_context_files_prompt(cwd=str(link), skip_soul=True)

        _set_trusted([str(link)])
        assert "REAL-RULES" in build_context_files_prompt(cwd=str(real), skip_soul=True)

    def test_trailing_slash_entry_normalizes(self, tmp_path):
        project = tmp_path / "proj"
        project.mkdir()
        (project / "AGENTS.md").write_text("SLASH-RULES", encoding="utf-8")
        _set_trusted([str(project) + os.sep])

        assert project_trust.is_project_trusted(project) is True
        assert "SLASH-RULES" in build_context_files_prompt(cwd=str(project), skip_soul=True)


class TestTrustCli:
    def test_trust_list_untrust_persist_and_change_gate(self, tmp_path, capsys):
        project = tmp_path / "repo"
        project.mkdir()
        (project / ".git").mkdir()
        (project / "AGENTS.md").write_text("CLI-RULES", encoding="utf-8")

        assert "CLI-RULES" not in build_context_files_prompt(cwd=str(project), skip_soul=True)

        assert _run_security(["trust", str(project)]) == 0
        assert "Trusted project" in capsys.readouterr().out
        assert project_trust.configured_trusted_projects() == [str(project.resolve())]
        assert "CLI-RULES" in build_context_files_prompt(cwd=str(project), skip_soul=True)

        assert _run_security(["list"]) == 0
        assert str(project.resolve()) in capsys.readouterr().out
        assert _run_security(["list", "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == [str(project.resolve())]

        assert _run_security(["untrust", str(project)]) == 0
        assert "Untrusted project" in capsys.readouterr().out
        assert project_trust.configured_trusted_projects() == []
        assert "CLI-RULES" not in build_context_files_prompt(cwd=str(project), skip_soul=True)

    def test_trust_resolves_subdir_to_project_root(self, tmp_path):
        project = tmp_path / "repo"
        project.mkdir()
        (project / ".git").mkdir()
        sub = project / "pkg"
        sub.mkdir()

        assert _run_security(["trust", str(sub)]) == 0
        assert project_trust.configured_trusted_projects() == [str(project.resolve())]

    def test_trust_rejects_non_directory(self, tmp_path, capsys):
        missing = tmp_path / "missing"
        assert _run_security(["trust", str(missing)]) == 2
        assert "Not a directory" in capsys.readouterr().out
