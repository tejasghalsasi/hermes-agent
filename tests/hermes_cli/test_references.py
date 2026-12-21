"""Tests for named references: config parsing, validation, CLI, and git checkout cache."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest

from hermes_cli import references
from hermes_cli.references import (
    ReferenceConfigError,
    add_reference,
    checkout_path,
    get_reference,
    load_references,
    normalize_remote,
    parse_reference,
    remove_reference,
    resolve_reference,
    sync_reference,
)


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def _make_bare_repo(tmp_path: Path) -> tuple[Path, Path]:
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    _git(seed, "config", "user.email", "tests@example.com")
    _git(seed, "config", "user.name", "Hermes Tests")
    (seed / "README.md").write_text("v1\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "v1")
    bare = tmp_path / "remote.git"
    _git(tmp_path, "clone", "--bare", str(seed), str(bare))
    return seed, bare


def test_parse_reference_shapes(tmp_path, monkeypatch):
    base = tmp_path / "profile"
    base.mkdir()
    docs = tmp_path / "docs"
    docs.mkdir()

    local = parse_reference("docs", "../docs", base_dir=base)
    assert local.kind == "path"
    assert local.path == docs.resolve()

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    shared = parse_reference("shared", "~/work/shared", base_dir=base)
    assert shared.kind == "path"
    assert shared.path == (home / "work" / "shared").resolve()

    git_ref = parse_reference(
        "effect",
        {"repository": "Effect-TS/effect", "branch": "main", "description": "Use for Effect", "hidden": True},
        base_dir=base,
    )
    assert git_ref.kind == "git"
    assert git_ref.repository == "Effect-TS/effect"
    assert git_ref.branch == "main"
    assert git_ref.description == "Use for Effect"
    assert git_ref.hidden is True


@pytest.mark.parametrize("alias", ["", "product docs", "docs/api", "docs,api", "docs`api"])
def test_validate_alias_rejects_invalid(alias):
    with pytest.raises(ReferenceConfigError):
        references.validate_alias(alias)


@pytest.mark.parametrize("alias", ["docs", "design-system", "my.ref", "sdk_2"])
def test_validate_alias_accepts_valid(alias):
    assert references.validate_alias(alias) == alias


@pytest.mark.parametrize(
    "entry",
    [
        {"path": "../docs", "repository": "Effect-TS/effect"},
        {},
        {"path": "../docs", "branch": "main"},
        {"repository": "Effect-TS/effect", "branch": "bad branch"},
        {"repository": "Effect-TS/effect", "branch": "-main"},
        {"repository": "Effect-TS/effect", "branch": "a..b"},
        {"path": "../docs", "description": 123},
        {"path": "../docs", "hidden": "yes"},
    ],
)
def test_parse_reference_rejects_invalid_entries(tmp_path, entry):
    with pytest.raises(ReferenceConfigError):
        parse_reference("ref", entry, base_dir=tmp_path)


@pytest.mark.parametrize("repository", ["/tmp/local", "../local", "~/local", "C:\\local"])
def test_normalize_remote_rejects_local_paths_as_repository(repository):
    with pytest.raises(ReferenceConfigError):
        normalize_remote(repository)


def test_normalize_remote_forms(tmp_path):
    gh = normalize_remote("Effect-TS/effect", "main")
    assert (gh.url, gh.host, gh.path, gh.branch) == (
        "https://github.com/Effect-TS/effect.git", "github.com", "Effect-TS/effect", "main")

    https = normalize_remote("https://github.com/Effect-TS/effect.git")
    assert (https.url, https.host, https.path) == (
        "https://github.com/Effect-TS/effect.git", "github.com", "Effect-TS/effect")

    scp = normalize_remote("git@gitlab.example.com:platform/sdk.git", "release/v2")
    assert (scp.url, scp.host, scp.path, scp.branch) == (
        "git@gitlab.example.com:platform/sdk.git", "gitlab.example.com", "platform/sdk", "release/v2")

    host_path = normalize_remote("gitlab.com/platform/sdk")
    assert (host_path.url, host_path.host, host_path.path) == (
        "https://gitlab.com/platform/sdk.git", "gitlab.com", "platform/sdk")

    ssh = normalize_remote("ssh://git@gitlab.example.com/platform/sdk.git")
    assert (ssh.host, ssh.path) == ("gitlab.example.com", "platform/sdk")

    cache = checkout_path(gh, home=tmp_path)
    assert cache == tmp_path / "references" / "repos" / "github.com" / "Effect-TS" / "effect@main"
    branch_cache = checkout_path(scp, home=tmp_path)
    assert branch_cache == tmp_path / "references" / "repos" / "gitlab.example.com" / "platform" / "sdk@release%2Fv2"


def test_git_reference_clones_and_syncs_refresh(hermes_home, tmp_path):
    seed, bare = _make_bare_repo(tmp_path)
    hermes_home.write_config({"references": {"lib": {"repository": f"file://{bare}"}}})

    spec = get_reference("lib")
    checkout = resolve_reference(spec)
    assert checkout == checkout_path(normalize_remote(f"file://{bare}"), home=hermes_home.path)
    assert (checkout / "README.md").read_text(encoding="utf-8") == "v1\n"

    (seed / "README.md").write_text("v2\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "v2")
    _git(seed, "push", str(bare), "main")

    assert sync_reference(spec).joinpath("README.md").read_text(encoding="utf-8") == "v2\n"


def test_git_reference_branch_checkout(hermes_home, tmp_path):
    seed, bare = _make_bare_repo(tmp_path)
    _git(seed, "checkout", "-b", "feature")
    (seed / "FEATURE.txt").write_text("feature\n", encoding="utf-8")
    _git(seed, "add", ".")
    _git(seed, "commit", "-m", "feature")
    _git(seed, "push", str(bare), "feature")

    hermes_home.write_config({"references": {
        "feat": {"repository": f"file://{bare}", "branch": "feature"},
    }})
    checkout = resolve_reference(get_reference("feat"))
    assert (checkout / "FEATURE.txt").read_text(encoding="utf-8") == "feature\n"
    assert checkout.name.endswith("@feature")


def test_add_list_remove_reference_roundtrip(hermes_home, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    spec = add_reference("docs", path=str(docs), description="Product docs")
    assert spec.kind == "path"
    assert spec.path == docs.resolve()

    loaded = load_references()
    assert list(loaded) == ["docs"]
    assert loaded["docs"].description == "Product docs"

    with pytest.raises(ReferenceConfigError, match="already exists"):
        add_reference("docs", path=str(docs))

    add_reference("docs", path=str(docs), overwrite=True)
    assert remove_reference("docs") is True
    assert remove_reference("docs") is False
    assert load_references() == {}


def test_dotted_alias_roundtrip(hermes_home, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    add_reference("my.docs", path=str(docs))
    assert get_reference("my.docs").path == docs.resolve()
    assert list(load_references()) == ["my.docs"]
    assert remove_reference("my.docs") is True


def test_parser_registers_references_command():
    from hermes_cli.main import _build_cli_parser

    parser, _ = _build_cli_parser(only_command="references")
    args = parser.parse_args(["references", "list"])
    assert args.command == "references"
    assert args.references_action == "list"
    assert callable(args.func)


def _run_cli(argv):
    from hermes_cli.subcommands.references import build_references_parser

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    build_references_parser(sub, cmd_references=references.references_command)
    args = parser.parse_args(["references", *argv])
    return references.references_command(args)


def test_cli_add_list_show_remove(hermes_home, tmp_path, capsys):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "api.md").write_text("# API\n", encoding="utf-8")

    assert _run_cli(["add", "docs", "--path", str(docs), "--description", "Product docs"]) == 0
    assert "Added reference 'docs'" in capsys.readouterr().out

    assert _run_cli(["list"]) == 0
    listing = capsys.readouterr().out
    assert "docs" in listing and "Product docs" in listing

    assert _run_cli(["list", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["references"][0]["alias"] == "docs"
    assert payload["references"][0]["exists"] is True

    assert _run_cli(["show", "docs", "--json"]) == 0
    show = json.loads(capsys.readouterr().out)
    assert show["kind"] == "path"
    assert show["resolved_path"] == str(docs.resolve())

    assert _run_cli(["add", "docs", "--path", str(docs)]) == 2
    assert "already exists" in capsys.readouterr().err
    assert _run_cli(["add", "docs", "--path", str(docs), "--force"]) == 0
    capsys.readouterr()

    assert _run_cli(["remove", "docs"]) == 0
    assert "Removed reference 'docs'" in capsys.readouterr().out
    assert _run_cli(["remove", "docs"]) == 1
    assert "no such reference" in capsys.readouterr().err
    assert _run_cli(["list"]) == 0
    assert "No references configured" in capsys.readouterr().out


def test_cli_add_remote_and_sync(hermes_home, tmp_path, capsys):
    _seed, bare = _make_bare_repo(tmp_path)
    assert _run_cli(["add", "lib", "--repository", f"file://{bare}"]) == 0
    capsys.readouterr()

    assert _run_cli(["list"]) == 0
    assert "not cached" in capsys.readouterr().out

    assert _run_cli(["sync", "lib", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["references"][0]["status"] == "synced"
    assert Path(payload["references"][0]["path"], "README.md").read_text(encoding="utf-8") == "v1\n"

    assert _run_cli(["list"]) == 0
    assert "(cached)" in capsys.readouterr().out
