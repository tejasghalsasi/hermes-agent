"""Formatter registry: config parsing, command expansion, execution, write integration, CLI."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys

import pytest

from agent import formatters
from agent.formatters import (
    BUILTIN_FORMATTERS,
    FormatResult,
    Formatter,
    format_file,
    load_formatters,
    render_command,
    resolve_formatter,
)
from hermes_cli import formatter_cmd
from terminal_backends.local import LocalEnvironment
from tools.builtin.files.operations import ShellFileOperations


def _upper_script() -> list[str]:
    """argv tail that uppercases the file passed as the final argument (in place)."""
    return [sys.executable, "-c",
            "import sys; p = sys.argv[1]; data = open(p, encoding='utf-8').read(); "
            "open(p, 'w', encoding='utf-8').write(data.upper())"]


def _upper_formatter(name: str = "upper", extensions: tuple[str, ...] = (".txt",)) -> Formatter:
    return Formatter(name=name, command=tuple(_upper_script()) + ("{file}",), extensions=extensions)


def _ops(tmp_path) -> ShellFileOperations:
    return ShellFileOperations(LocalEnvironment(cwd=str(tmp_path)), cwd=str(tmp_path))


# ── Registry parsing ────────────────────────────────────────────────────────

def test_load_formatters_empty_and_non_mapping():
    assert load_formatters({}) == []
    assert load_formatters({"formatters": None}) == []
    assert load_formatters({"formatters": ["ruff"]}) == []
    assert load_formatters({"formatters": {}}) == []


def test_builtin_preset_is_opt_in_and_aliases_are_not_enabled_by_default():
    # A built-in name only becomes active when named under formatters:.
    assert load_formatters({}) == []
    entries = load_formatters({"formatters": {"ruff": {}}})
    assert len(entries) == 1
    ruff = entries[0]
    assert ruff.name == "ruff"
    assert ruff.command == tuple(BUILTIN_FORMATTERS["ruff"]["command"])
    assert ruff.extensions == (".py", ".pyi")
    assert ruff.builtin is True


def test_custom_entry_normalizes_command_string_extensions_environment_timeout():
    entries = load_formatters({"formatters": {
        "black": {
            "command": "black --quiet {file}",
            "extensions": "py",
            "environment": {"BLACK_CACHE_DIR": "/tmp/cache", "N": 1},
            "timeout": 5,
        },
    }})
    assert len(entries) == 1
    fmt = entries[0]
    assert fmt.name == "black"
    assert fmt.command == ("black", "--quiet", "{file}")
    assert fmt.extensions == (".py",)
    assert dict(fmt.environment) == {"BLACK_CACHE_DIR": "/tmp/cache", "N": "1"}
    assert fmt.timeout == 5.0
    assert fmt.builtin is False


def test_custom_command_overrides_preset_extensions_and_disabled_entries_drop():
    entries = load_formatters({"formatters": {
        "ruff": {"command": ["ruff", "format", "--line-length", "100", "{file}"], "extensions": [".py", "PYI"]},
        "prettier": False,
        "gofmt": {"enabled": False},
    }})
    assert [f.name for f in entries] == ["ruff"]
    assert entries[0].extensions == (".py", ".pyi")
    assert entries[0].command[0:2] == ("ruff", "format")
    assert entries[0].builtin is False


@pytest.mark.parametrize("entry", [
    {"command": ["x"]},                         # no extensions, not a preset
    {"extensions": [".py"]},                    # no command, not a preset
    {"command": [], "extensions": [".py"]},     # empty command
    {"command": ["x"], "extensions": []},       # empty extensions
    {"command": ["x"], "extensions": [".py"], "timeout": 0},
    {"command": ["x"], "extensions": [".py"], "timeout": True},
    {"command": ["x"], "extensions": [".py"], "environment": "NOPE"},
    {"command": ["x"], "extensions": [".py"], "environment": {"A=B": "1"}},
    "ruff",                                     # wrong entry type
])
def test_malformed_entries_are_ignored_not_raised(entry):
    assert load_formatters({"formatters": {"bad": entry}}) == []


def test_resolve_matches_first_extension_and_render_handles_placeholder():
    entries = load_formatters({"formatters": {
        "first": {"command": ["first", "{file}"], "extensions": [".ts"]},
        "second": {"command": ["second", "--write"], "extensions": [".ts", ".js"]},
    }})
    assert [f.name for f in entries] == ["first", "second"]
    ts = resolve_formatter("a/b.ts", entries)
    assert ts is not None and ts.name == "first"
    js = resolve_formatter("a/b.js", entries)
    assert js is not None and js.name == "second"
    assert resolve_formatter("a/b.py", entries) is None
    assert resolve_formatter("Makefile", entries) is None

    assert render_command(entries[0], "/tmp/x.ts") == ["first", "/tmp/x.ts"]
    # No {file} token: the path is appended last.
    assert render_command(js, "/tmp/x.js") == ["second", "--write", "/tmp/x.js"]
    # Placeholder inside a token still expands in place.
    fmt = Formatter(name="x", command=("tool", "--out={file}", "{file}"), extensions=(".txt",))
    assert render_command(fmt, "/tmp/a.txt") == ["tool", "--out=/tmp/a.txt", "/tmp/a.txt"]


# ── Execution ───────────────────────────────────────────────────────────────

def test_format_file_runs_formatter_and_reports_change(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("hello\n", encoding="utf-8")
    registry = [_upper_formatter()]
    result = format_file(str(target), formatters=registry)
    assert result == FormatResult(formatter="upper", success=True, changed=True)
    assert target.read_text(encoding="utf-8") == "HELLO\n"


def test_format_file_unchanged_and_environment_merged(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("READY\n", encoding="utf-8")
    script = [sys.executable, "-c",
              "import os, sys; p = sys.argv[1]; open(p, 'w').write(os.environ['FMT_MARK'])",
              "{file}"]
    fmt = Formatter(name="env", command=tuple(script), extensions=(".txt",), environment={"FMT_MARK": "from-env"})
    result = format_file(str(target), formatters=[fmt])
    assert result.success and result.changed
    assert result.output == ""
    assert target.read_text(encoding="utf-8") == "from-env"
    # Running again yields changed=False (same content).
    again = format_file(str(target), formatters=[fmt])
    assert again.success and again.changed is False


def test_format_file_no_match_missing_binary_failure_and_timeout(tmp_path):
    target = tmp_path / "a.txt"
    target.write_text("keep\n", encoding="utf-8")

    none = format_file(str(target), formatters=[])
    assert none.formatter is None and none.skipped and none.success
    assert "no formatter configured" in none.message

    missing = Formatter(name="ghost", command=("definitely-not-a-real-binary-xyz", "{file}"), extensions=(".txt",))
    res = format_file(str(target), formatters=[missing])
    assert res.formatter == "ghost" and res.skipped and res.success
    assert "not installed" in res.message
    assert target.read_text(encoding="utf-8") == "keep\n"

    failing = Formatter(
        name="fail",
        command=(sys.executable, "-c", "import sys; print('bad syntax'); sys.exit(3)"),
        extensions=(".txt",),
    )
    res = format_file(str(target), formatters=[failing])
    assert res.formatter == "fail" and not res.success and not res.changed
    assert "exited with status 3" in res.message
    assert "bad syntax" in res.output

    slow = Formatter(
        name="slow",
        command=(sys.executable, "-c", "import time; time.sleep(5)"),
        extensions=(".txt",),
        timeout=0.2,
    )
    res = format_file(str(target), formatters=[slow])
    assert res.formatter == "slow" and not res.success
    assert "timed out after 0.2s" in res.message

    missing_file = format_file(str(tmp_path / "absent.txt"), formatters=[_upper_formatter()])
    assert not missing_file.success and "file not found" in missing_file.message


# ── write_file / patch integration ──────────────────────────────────────────

def test_write_file_runs_configured_formatter_and_records_final_content(tmp_path, monkeypatch):
    registry = [_upper_formatter()]
    monkeypatch.setattr(formatters, "load_formatters", lambda config=None: list(registry))
    ops = _ops(tmp_path)
    target = tmp_path / "a.txt"
    result = ops.write_file(str(target), "hello\n")
    assert result.error is None
    assert target.read_text(encoding="utf-8") == "HELLO\n"
    assert result.formatter == {"formatter": "upper", "success": True, "changed": True}
    assert result._final_content == "HELLO\n"
    assert result._content_sha256 == hashlib.sha256(b"HELLO\n").hexdigest()
    payload = result.to_dict()
    assert payload["formatter"]["formatter"] == "upper"
    assert "_final_content" not in payload


def test_write_file_without_formatter_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(formatters, "load_formatters", lambda config=None: [])
    ops = _ops(tmp_path)
    target = tmp_path / "a.txt"
    result = ops.write_file(str(target), "plain\n")
    assert result.error is None and result.formatter is None
    assert target.read_text(encoding="utf-8") == "plain\n"


def test_failing_formatter_never_fails_the_write(tmp_path, monkeypatch):
    failing = Formatter(name="broken", command=(sys.executable, "-c", "import sys; sys.exit(2)"), extensions=(".txt",))
    monkeypatch.setattr(formatters, "load_formatters", lambda config=None: [failing])
    ops = _ops(tmp_path)
    target = tmp_path / "a.txt"
    result = ops.write_file(str(target), "still here\n")
    assert result.error is None
    assert target.read_text(encoding="utf-8") == "still here\n"
    assert result.formatter is not None and result.formatter["success"] is False
    assert result.formatter["formatter"] == "broken"


def test_patch_replace_verifies_against_formatter_output(tmp_path, monkeypatch):
    registry = [_upper_formatter()]
    monkeypatch.setattr(formatters, "load_formatters", lambda config=None: list(registry))
    ops = _ops(tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("HELLO\n", encoding="utf-8")
    result = ops.patch_replace(str(target), "HELLO", "world")
    assert result.success and result.error is None
    assert target.read_text(encoding="utf-8") == "WORLD\n"
    assert "+WORLD" in result.diff
    assert result.formatter == {"formatter": "upper", "success": True, "changed": True}
    assert result.to_dict()["formatter"]["formatter"] == "upper"


# ── CLI surface ─────────────────────────────────────────────────────────────

def _parse(argv):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    formatter_cmd.register_subparser(sub)
    return parser.parse_args(argv)


def test_cli_list_and_which_json(tmp_path, monkeypatch, capsys):
    registry = load_formatters({"formatters": {"pyfmt": {"command": [_upper_formatter().command[0], "-c", "pass", "{file}"], "extensions": [".txt"]}}})
    monkeypatch.setattr(formatters, "load_formatters", lambda config=None: list(registry))

    args = _parse(["formatter", "list", "--json"])
    assert formatter_cmd.run_formatter_command(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert [row["name"] for row in payload["formatters"]] == ["pyfmt"]
    assert payload["formatters"][0]["extensions"] == [".txt"]
    assert any(row["name"] == "ruff" for row in payload["builtins"])

    args = _parse(["formatter", "which", "x.txt", "--json"])
    assert formatter_cmd.run_formatter_command(args) == 0
    which = json.loads(capsys.readouterr().out)
    assert which["formatter"]["name"] == "pyfmt"

    args = _parse(["formatter", "which", "x.py"])
    assert formatter_cmd.run_formatter_command(args) == 1
    assert "no formatter configured" in capsys.readouterr().out


def test_cli_run_formats_file_and_reports_skip(tmp_path, monkeypatch, capsys):
    registry = [_upper_formatter()]
    monkeypatch.setattr(formatters, "load_formatters", lambda config=None: list(registry))
    target = tmp_path / "a.txt"
    target.write_text("hey\n", encoding="utf-8")

    args = _parse(["formatter", "run", str(target), "--json"])
    assert formatter_cmd.run_formatter_command(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"][0]["ok"] is True
    assert payload["results"][0]["changed"] is True
    assert target.read_text(encoding="utf-8") == "HEY\n"

    args = _parse(["formatter", "run", str(tmp_path / "other.py")])
    assert formatter_cmd.run_formatter_command(args) == 1
    assert "skipped" in capsys.readouterr().out
