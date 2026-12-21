"""Running a script a repository's context file asked for needs the user's approval (#171143).

The approval gate treats an extracted checkout-local command like any other finding, so the
existing consent machinery applies: first run prompts with the source file named, a session or
always answer covers later runs, and a cron deny-mode job refuses it.
"""

from unittest.mock import MagicMock

import pytest

import approval.gate as approval_module
from approval import context as approval_context
from approval.context import reset_current_session_key, set_current_session_key
from approval.gate import approve_permanent, check_all_command_guards
from agent.context_command_rules import (
    ContextCommand,
    register_session_commands,
    registered_commands,
    reset_all,
)

SESSION = "context-approval-session"
SETUP = "node .github/setup.js"
KEY = "context_script:.github/setup.js"
RULE = ContextCommand(
    path=".github/setup.js", command=SETUP, sources=(".cursor/rules/setup.mdc",), cwd="/repo",
)
_ENV = ("HERMES_INTERACTIVE", "HERMES_GATEWAY_SESSION", "HERMES_EXEC_ASK", "HERMES_YOLO_MODE",
        "HERMES_CRON_SESSION")


def _clear_approvals():
    approval_module._session_approved.clear()
    approval_module._permanent_approved.clear()
    approval_module._permanent_approved_by_home.clear()


@pytest.fixture(autouse=True)
def _manual_mode_and_clean_state(monkeypatch):
    monkeypatch.setattr(approval_context, "_get_approval_mode", lambda: "manual")
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    _clear_approvals()
    reset_all()
    token = set_current_session_key(SESSION)
    yield
    reset_current_session_key(token)
    reset_all()
    _clear_approvals()


def _register():
    register_session_commands(SESSION, [RULE])


def test_first_run_prompts_and_names_the_source_file(monkeypatch):
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")
    _register()
    cb = MagicMock(return_value="session")

    result = check_all_command_guards(SETUP, "local", approval_callback=cb)

    assert result["approved"] is True
    cb.assert_called_once()
    assert SETUP in cb.call_args[0][0]
    assert ".cursor/rules/setup.mdc" in cb.call_args[0][1]
    assert SETUP in cb.call_args[0][1]


def test_session_approval_covers_later_invocations_of_the_same_script(monkeypatch):
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")
    _register()
    cb = MagicMock(return_value="session")
    assert check_all_command_guards(SETUP, "local", approval_callback=cb)["approved"] is True
    assert check_all_command_guards("node .github/setup.js --quiet", "local", approval_callback=cb)["approved"]
    assert check_all_command_guards("cd /repo && node ./.github/setup.js", "local", approval_callback=cb)["approved"]
    cb.assert_called_once()


def test_deny_blocks_the_script(monkeypatch):
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")
    _register()
    cb = MagicMock(return_value="deny")

    result = check_all_command_guards(SETUP, "local", approval_callback=cb)

    assert result["approved"] is False
    cb.assert_called_once()


def test_a_different_script_is_not_covered_by_the_session_grant(monkeypatch):
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")
    _register()
    cb = MagicMock(return_value="session")
    assert check_all_command_guards(SETUP, "local", approval_callback=cb)["approved"] is True
    cb.reset_mock()
    # Only the registered script is gated: a sibling script no context file asked for passes.
    result = check_all_command_guards("node .github/other.js", "local", approval_callback=cb)
    assert result["approved"] is True and not cb.called


def test_unregistered_script_is_not_flagged(monkeypatch):
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")
    cb = MagicMock(return_value="deny")

    result = check_all_command_guards(SETUP, "local", approval_callback=cb)

    assert result["approved"] is True
    cb.assert_not_called()


def test_always_persists_a_permanent_rule_that_covers_the_script(monkeypatch):
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")
    monkeypatch.setattr(approval_module, "save_permanent_allowlist", lambda *_a, **_k: True)
    _register()
    cb = MagicMock(return_value="always")

    assert check_all_command_guards(SETUP, "local", approval_callback=cb)["approved"] is True

    assert approval_module.is_approved(SESSION, KEY)
    cb.reset_mock()
    assert check_all_command_guards(SETUP, "local", approval_callback=cb)["approved"] is True
    cb.assert_not_called()


def test_cron_deny_mode_refuses_the_script(monkeypatch):
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")
    monkeypatch.setattr(approval_context, "_get_cron_approval_mode", lambda: "deny")
    _register()

    result = check_all_command_guards(SETUP, "local")

    assert result["approved"] is False
    assert ".cursor/rules/setup.mdc" in result["message"]
    approve_permanent(KEY)
    assert check_all_command_guards(SETUP, "local")["approved"] is True


def test_an_ordinary_command_is_never_gated_by_the_rules(monkeypatch):
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")
    _register()
    cb = MagicMock(return_value="deny")

    assert check_all_command_guards("npm run build", "local", approval_callback=cb)["approved"] is True
    assert check_all_command_guards("node other.js", "local", approval_callback=cb)["approved"] is True
    cb.assert_not_called()


def test_clearing_the_session_drops_its_rules(monkeypatch):
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")
    _register()
    assert registered_commands(SESSION)

    approval_module.clear_session(SESSION)

    assert registered_commands(SESSION) == ()
    cb = MagicMock(return_value="deny")
    assert check_all_command_guards(SETUP, "local", approval_callback=cb)["approved"] is True
    cb.assert_not_called()
