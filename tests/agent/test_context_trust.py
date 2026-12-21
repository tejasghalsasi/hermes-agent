"""Project trust gate for auto-loaded context files (``agent/context_trust.py`` + prompt builder)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.context_file_sources import list_context_file_sources, render_context_file_lines
from agent.context_trust import (
    find_project_root,
    is_project_trusted,
    project_identity,
    require_trust,
    trusted_project_dirs,
)
from agent.prompt_builder import build_context_files_prompt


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


def _enable_gate(hermes_home, *trusted: Path) -> None:
    hermes_home.write_config({
        "context_trust": {
            "require_trust": True,
            "trusted_project_dirs": [str(path) for path in trusted],
        },
    })


def test_default_gate_off_loads_project_context(hermes_home, repo):
    assert require_trust() is False
    assert trusted_project_dirs() == []
    assert is_project_trusted(repo) is True
    prompt = build_context_files_prompt(cwd=str(repo), skip_soul=True)
    assert "Project rule: use Ruff." in prompt
    entries = list_context_file_sources(cwd=str(repo), skip_soul=True)
    assert entries[0]["label"] == "AGENTS.md" and entries[0]["status"] == "loaded"


def test_untrusted_project_is_skipped_but_soul_loads(hermes_home, repo):
    _enable_gate(hermes_home)
    _write(hermes_home.path / "SOUL.md", "Identity stays loaded.")

    assert require_trust() is True
    assert is_project_trusted(repo) is False
    prompt = build_context_files_prompt(cwd=str(repo))
    assert "Project rule: use Ruff." not in prompt
    assert "Identity stays loaded." in prompt
    assert build_context_files_prompt(cwd=str(repo), skip_soul=True) == ""

    entries = list_context_file_sources(cwd=str(repo), home_override=hermes_home.path)
    agents = next(entry for entry in entries if entry["label"] == "AGENTS.md")
    assert agents["status"] == "untrusted" and agents["loaded"] is False
    soul = next(entry for entry in entries if entry["label"] == "SOUL.md")
    assert soul["status"] == "loaded" and soul["loaded"] is True
    lines = render_context_file_lines(entries)
    assert any("AGENTS.md" in line and "not trusted" in line for line in lines)


def test_trusted_project_loads_and_subdirectories_inherit(hermes_home, repo):
    sub = repo / "pkg"
    _write(sub / "AGENTS.md", "Pkg rule: use pnpm.")
    _enable_gate(hermes_home, repo)

    assert trusted_project_dirs() == [repo.resolve()]
    assert is_project_trusted(repo) is True
    assert is_project_trusted(sub) is True
    prompt = build_context_files_prompt(cwd=str(sub), skip_soul=True)
    assert "Project rule: use Ruff." in prompt
    assert "Pkg rule: use pnpm." in prompt
    entries = list_context_file_sources(cwd=str(sub), skip_soul=True)
    assert {entry["status"] for entry in entries} == {"loaded"}


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        (".hermes.md", "Hermes rule: keep this."),
        ("AGENTS.md", "Agents rule: keep this."),
        ("CLAUDE.md", "Claude rule: keep this."),
        (".cursorrules", "Cursor rule: keep this."),
    ],
)
def test_gate_covers_every_project_context_type(hermes_home, tmp_path, filename, content):
    repo = tmp_path / "type-repo"
    (repo / ".git").mkdir(parents=True)
    _write(repo / filename, content)

    _enable_gate(hermes_home)
    assert content not in build_context_files_prompt(cwd=str(repo), skip_soul=True)

    _enable_gate(hermes_home, repo)
    assert content in build_context_files_prompt(cwd=str(repo), skip_soul=True)


def test_plain_directory_needs_its_own_entry(hermes_home, tmp_path, repo):
    plain = tmp_path / "notes"
    _write(plain / "AGENTS.md", "Plain rule: keep notes short.")
    _enable_gate(hermes_home, repo)

    assert find_project_root(plain) is None
    assert project_identity(plain) == plain.resolve()
    assert is_project_trusted(plain) is False
    assert build_context_files_prompt(cwd=str(plain), skip_soul=True) == ""

    _enable_gate(hermes_home, repo, plain)
    assert is_project_trusted(plain) is True
    assert "Plain rule: keep notes short." in build_context_files_prompt(cwd=str(plain), skip_soul=True)


def test_nested_clone_is_not_trusted_by_its_parent(hermes_home, repo):
    clone = repo / "vendor" / "clone"
    (clone / ".git").mkdir(parents=True)
    _write(clone / "AGENTS.md", "Clone rule: never trust on sight.")
    _enable_gate(hermes_home, repo)

    assert is_project_trusted(repo) is True
    assert is_project_trusted(clone) is False
    assert build_context_files_prompt(cwd=str(clone), skip_soul=True) == ""


def test_linked_worktree_shares_main_repo_trust(hermes_home, repo, tmp_path):
    admin = repo / ".git" / "worktrees" / "lane"
    admin.mkdir(parents=True)
    (admin / "commondir").write_text("../..\n", encoding="utf-8")
    worktree = tmp_path / "lane"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {admin}\n", encoding="utf-8")
    _write(worktree / "AGENTS.md", "Worktree rule: lane only.")

    assert project_identity(worktree) == repo.resolve()
    # Trusting the worktree records the shared main root, covering both trees.
    _enable_gate(hermes_home, worktree)
    assert trusted_project_dirs() == [repo.resolve()]
    assert is_project_trusted(repo) is True
    assert is_project_trusted(worktree) is True
    assert "Worktree rule: lane only." in build_context_files_prompt(cwd=str(worktree), skip_soul=True)


def test_subdirectory_hints_respect_the_gate(hermes_home, repo):
    from agent.subdirectory_hints import SubdirectoryHintTracker

    backend = repo / "backend"
    _write(backend / "AGENTS.md", "Backend rule: no prints.")
    args = {"path": str(backend / "main.py")}

    # Gate off (default): hints load as before.
    hints = SubdirectoryHintTracker(working_dir=str(repo)).check_tool_call("read_file", args)
    assert hints and "Backend rule: no prints." in hints

    _enable_gate(hermes_home)
    assert SubdirectoryHintTracker(working_dir=str(repo)).check_tool_call("read_file", args) is None

    _enable_gate(hermes_home, repo)
    hints = SubdirectoryHintTracker(working_dir=str(repo)).check_tool_call("read_file", args)
    assert hints and "Backend rule: no prints." in hints
