"""Tests for `@ref:<alias>` expansion of configured named references."""

from __future__ import annotations

import subprocess
from pathlib import Path

from agent.context_references import parse_context_references, preprocess_context_references


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def _make_bare_repo(tmp_path: Path) -> Path:
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "tests@example.com")
    _git(seed, "config", "user.name", "Hermes Tests")
    (seed / "README.md").write_text("# Remote docs\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "initial")
    bare = tmp_path / "remote.git"
    _git(tmp_path, "clone", "--bare", str(seed), str(bare))
    return bare


def test_parse_ref_reference():
    refs = parse_context_references("Read @ref:docs and @file:README.md")
    assert [ref.kind for ref in refs] == ["ref", "file"]
    assert refs[0].target == "docs"


def test_ref_expands_configured_local_directory(hermes_home, tmp_path):
    docs = tmp_path / "elsewhere" / "docs"
    docs.mkdir(parents=True)
    (docs / "api.md").write_text("# API\n", encoding="utf-8")
    cwd = tmp_path / "project"
    cwd.mkdir()
    hermes_home.write_config({"references": {
        "docs": {"path": str(docs), "description": "Use for product behavior"},
    }})

    result = preprocess_context_references("Summarize @ref:docs", cwd=cwd, context_length=100_000)

    assert result.expanded
    assert not result.warnings
    assert "🔎 @ref:docs" in result.message
    assert "Use for product behavior" in result.message
    assert f"Path: {docs.resolve()}" in result.message
    assert "api.md" in result.message
    assert "--- Attached Context ---" in result.message


def test_ref_unknown_alias_warns(hermes_home, tmp_path):
    hermes_home.write_config({})
    result = preprocess_context_references("Read @ref:missing", cwd=tmp_path, context_length=100_000)

    assert result.expanded
    assert any("unknown reference" in warning for warning in result.warnings)
    assert "--- Attached Context ---" not in result.message


def test_ref_blocks_credential_directory(hermes_home, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    ssh = home / ".ssh"
    ssh.mkdir()
    (ssh / "id_rsa").write_text("secret\n", encoding="utf-8")
    hermes_home.write_config({"references": {"keys": {"path": str(ssh)}}})

    result = preprocess_context_references("Read @ref:keys", cwd=tmp_path, context_length=100_000)

    assert result.expanded
    assert any("credential" in warning for warning in result.warnings)
    assert "id_rsa" not in result.message


def test_ref_clones_remote_git_reference(hermes_home, tmp_path):
    bare = _make_bare_repo(tmp_path)
    cwd = tmp_path / "project"
    cwd.mkdir()
    hermes_home.write_config({"references": {
        "lib": {"repository": f"file://{bare}", "description": "Shared library"},
    }})

    result = preprocess_context_references("Read @ref:lib", cwd=cwd, context_length=100_000)

    assert result.expanded
    assert not result.warnings
    assert "🔎 @ref:lib" in result.message
    assert "Shared library" in result.message
    assert "README.md" in result.message
    assert (hermes_home.path / "references" / "repos" / "local").is_dir()
