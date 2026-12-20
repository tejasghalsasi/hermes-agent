"""``hermes completion <shell>`` is a read-only metadata path (#173263).

Shell startup files evaluate ``$(hermes completion bash)`` on every new shell, so a stale
self-managed install must print the script without syncing dependencies, running the
source-update tail, consuming a pending update, or warning about an out-of-sync install.
The next regular launch still performs the owed repair.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import main, venv_sync


COMPLETION_ARGVS = [
    ["completion"],
    ["completion", "bash"],
    ["completion", "zsh"],
    ["completion", "fish"],
    ["-p", "work", "completion", "bash"],
]


@pytest.fixture(autouse=True)
def _no_tool_downloads(monkeypatch):
    """These tests cover the launch decision, not PM's lockfile tool publication."""
    import pm.client

    monkeypatch.setattr(pm.client, "ensure_tools_for_sync", lambda: None)


def _self_checkout(tmp_path, monkeypatch):
    """A self-managed source checkout whose dependency state is stale."""
    root = tmp_path / "checkout"
    root.mkdir()
    (root / ".git").mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='example'\n", encoding="utf-8")
    (root / "install-stamp.json").write_text(
        json.dumps({"updateMechanism": "self"}), encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("HERMES_DISABLE_LAZY_INSTALLS", raising=False)
    # A supervised-launcher marker inherited from the test runner would leave an owed
    # tail to `hermes update` instead of exercising the normal launch repair path.
    monkeypatch.delenv("HERMES_SUPERVISED_CHILD", raising=False)
    monkeypatch.delenv("HERMES_S6_SUPERVISED_CHILD", raising=False)
    return root


def _forbid_install_work(monkeypatch, *, label: str = "completion"):
    """Make every currency check, sync, update tail or publication fail the test."""
    import pm
    import pm.client
    from hermes_cli import _launchers, update_custody

    def forbidden(name):
        def fail(*args, **kwargs):
            pytest.fail(f"{label} path reached {name}")
        return fail

    monkeypatch.setattr(pm, "venv_is_current", forbidden("pm.venv_is_current"))
    monkeypatch.setattr(pm, "sync_venv", forbidden("pm.sync_venv"))
    monkeypatch.setattr(pm.client, "ensure_tools_for_sync", forbidden("pm.client.ensure_tools_for_sync"))
    monkeypatch.setattr(venv_sync, "_launch_venv_is_current", forbidden("venv_sync._launch_venv_is_current"))
    monkeypatch.setattr(venv_sync, "_sync_source_dependencies", forbidden("venv_sync._sync_source_dependencies"))
    monkeypatch.setattr(venv_sync, "_finish_source_update", forbidden("venv_sync._finish_source_update"))
    monkeypatch.setattr(venv_sync, "publish_launchers", forbidden("venv_sync.publish_launchers"))
    monkeypatch.setattr(_launchers, "resolve_store_python", forbidden("_launchers.resolve_store_python"))
    monkeypatch.setattr(update_custody, "run", forbidden("update_custody.run"))


@pytest.mark.parametrize("argv", COMPLETION_ARGVS)
def test_completion_launch_leaves_stale_install_and_pending_update_untouched(
        tmp_path, monkeypatch, capsys, argv):
    """Completion answers from the tree: no currency check, sync, tail or marker consumption."""
    root = _self_checkout(tmp_path, monkeypatch)
    pending = venv_sync.arm_completion(root)
    stamp_before = (root / "install-stamp.json").read_text(encoding="utf-8")
    _forbid_install_work(monkeypatch)

    assert venv_sync.prepare_launch(root, argv) is None

    assert pending.is_file(), "completion consumed the pending source update"
    assert (root / "install-stamp.json").read_text(encoding="utf-8") == stamp_before
    out, err = capsys.readouterr()
    assert out == "" and err == ""


def test_read_only_metadata_command_predicate_covers_only_completion():
    from hermes_cli._parser import command_argv

    for argv in COMPLETION_ARGVS:
        assert venv_sync.is_read_only_metadata_command(command_argv(argv)), argv
    for argv in ([], ["chat"], ["update"], ["pm", "install"], ["gateway", "status"], ["completionish"]):
        assert not venv_sync.is_read_only_metadata_command(command_argv(argv)), argv


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_completion_still_emits_the_script(tmp_path, monkeypatch, capsys, shell):
    """The read-only path still prints the generated script (stdout only) and warns nothing."""
    root = _self_checkout(tmp_path, monkeypatch)
    pending = venv_sync.arm_completion(root)
    _forbid_install_work(monkeypatch)

    assert venv_sync.prepare_launch(root, ["completion", shell]) is None
    parser, _ = main._build_cli_parser()
    main.cmd_completion(SimpleNamespace(shell=shell), parser)

    out, err = capsys.readouterr()
    assert err == ""
    if shell == "bash":
        assert "_hermes_completion()" in out
        assert "complete -F _hermes_completion hermes" in out
    elif shell == "zsh":
        assert "#compdef hermes" in out
    else:
        assert "complete -c hermes" in out
    assert pending.is_file()


def _stub_fast_launchers(monkeypatch):
    monkeypatch.setattr("hermes_cli.boot_bootstrap.maybe_run_boot_bootstrap", lambda _root: None)
    for name in ("_try_termux_fast_tui_launch", "_try_termux_fast_cli_launch",
                 "_try_fast_serve_launch", "_try_fast_chat_launch"):
        monkeypatch.setattr(main, name, lambda: False)


@pytest.mark.parametrize("argv", COMPLETION_ARGVS)
def test_completion_skips_passive_install_out_of_sync_warning(monkeypatch, capsys, argv):
    """The startup PM verdict (``⚠ install out of sync``) must not run for completion."""
    _stub_fast_launchers(monkeypatch)
    checked = []
    monkeypatch.setattr(venv_sync, "check_runtime",
                        lambda root: checked.append(root) or "install out of sync (test)")
    monkeypatch.setattr(main, "_build_cli_parser", lambda *args, **kwargs: sys.exit(0))
    monkeypatch.setattr(sys, "argv", ["hermes", *argv])

    with pytest.raises(SystemExit):
        main.main()

    out, err = capsys.readouterr()
    assert checked == [], "completion ran the passive PM startup check"
    assert "install out of sync" not in err


@pytest.mark.parametrize("argv", [["status"], ["gateway", "status"], ["update", "--check"]])
def test_normal_dispatch_still_checks_install_runtime(monkeypatch, argv):
    """The completion exemption must not silence the passive verdict for real launches."""
    _stub_fast_launchers(monkeypatch)
    checked = []
    monkeypatch.setattr(venv_sync, "check_runtime",
                        lambda root: checked.append(root) or None)
    monkeypatch.setattr(main, "_build_cli_parser", lambda *args, **kwargs: sys.exit(0))
    monkeypatch.setattr(sys, "argv", ["hermes", *argv])

    with pytest.raises(SystemExit):
        main.main()

    assert len(checked) == 1


def test_next_regular_launch_still_repairs_the_stale_install(tmp_path, monkeypatch):
    """Completion leaves the stale state intact; the next normal launch repairs it."""
    import pm
    from hermes_cli import _launchers, update_custody

    root = _self_checkout(tmp_path, monkeypatch)
    pending = venv_sync.arm_completion(root)

    with monkeypatch.context() as forbid:
        _forbid_install_work(forbid)
        assert venv_sync.prepare_launch(root, ["completion", "bash"]) is None
    assert pending.is_file(), "completion consumed the pending source update"

    syncs: list = []
    tails: list = []
    monkeypatch.setattr(pm, "venv_is_current", lambda **kwargs: False)
    monkeypatch.setattr(pm, "sync_venv", lambda *args, **kwargs: syncs.append((args, kwargs)))
    monkeypatch.setattr(venv_sync, "publish_launchers", lambda *args, **kwargs: None)
    monkeypatch.setattr(_launchers, "resolve_store_python", lambda *args, **kwargs: Path(sys.executable))
    monkeypatch.setattr(
        update_custody, "run",
        lambda command, **kwargs: tails.append(command) or subprocess.CompletedProcess(command, 0),
    )

    assert venv_sync.prepare_launch(root, []) == Path(sys.executable)

    assert len(syncs) == 1, "the next regular launch skipped dependency sync"
    assert len(tails) == 1, "the next regular launch skipped the source-update tail"
    assert not pending.is_file(), "the next regular launch left the pending update unconsumed"
