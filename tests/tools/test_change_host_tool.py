"""Model-facing execution-host switching: ``change_host`` tool, persisted state, dispatch default."""
from __future__ import annotations

import json

import pytest

from hermes_cli import gateway_connections as store
from tools.change_host_tool import change_host_tool
from tools.registry import registry
from tools.terminal_tool import clear_task_env_overrides
from tools.toolsets import TOOLSETS, _HERMES_CORE_TOOLS
from tools.user_device import hosts
from tools.user_device.binding import bind_turn_route, ssh_machine_env_key, unbind_turn_route
from tools.user_device.dispatch import device_dispatch


@pytest.fixture
def machines(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    store.save_connection({"kind": "ssh", "label": "Devbox", "host": "devbox.lan", "user": "alice",
                           "port": 2222, "agentExec": True})
    store.save_connection({"kind": "ssh", "label": "Readonly", "host": "ro.lan", "agentExec": False})
    store.save_connection({"kind": "remote", "label": "RemoteGW", "url": "http://gw.lan:9119", "token": "tok"})
    return tmp_path


def test_change_host_is_registered_in_the_core_hosts_toolset():
    entry = registry.get_entry("change_host")
    assert entry is not None and entry.toolset == "hosts"
    assert entry.schema["parameters"]["properties"]["host"]["type"] == "string"
    assert TOOLSETS["hosts"]["tools"] == ["change_host"]
    assert "change_host" in _HERMES_CORE_TOOLS


def test_change_host_lists_switches_and_persists_per_session(machines):
    status = json.loads(change_host_tool(session_id="sess-1"))
    assert status["current"] == "agent"
    assert status["default"] == "agent"
    assert status["session_override"] is None
    assert status["changed"] is False
    assert [row["id"] for row in status["hosts"]] == ["agent", "devbox"]
    devbox = status["hosts"][1]
    assert devbox["kind"] == "ssh" and devbox["label"] == "Devbox"
    assert devbox["target"] == "alice@devbox.lan:2222"

    switched = json.loads(change_host_tool("Devbox", session_id="sess-1"))  # label resolves to the id
    assert switched["changed"] is True
    assert switched["previous"] == "agent"
    assert switched["current"] == "devbox"
    assert switched["session_override"] == "devbox"
    assert hosts.active_host(session_id="sess-1") == "devbox"
    # Another session keeps its own (unset) choice.
    assert hosts.active_host(session_id="sess-2") == "agent"

    doc = json.loads((machines / "active-hosts.json").read_text())
    assert doc["sessions"]["sess-1"]["host"] == "devbox"

    again = json.loads(change_host_tool("devbox", session_id="sess-1"))
    assert again["changed"] is False and again["current"] == "devbox"
    assert json.loads(change_host_tool(session_id="sess-1"))["current"] == "devbox"


def test_profile_default_applies_to_new_sessions_and_explicit_agent_overrides_it(machines):
    assert hosts.set_profile_default_host("devbox") == "devbox"
    assert hosts.profile_default_host() == "devbox"
    assert hosts.active_host(session_id="fresh") == "devbox"
    assert json.loads(change_host_tool(session_id="fresh"))["session_override"] is None

    switched = json.loads(change_host_tool("agent", session_id="fresh"))
    assert switched["current"] == "agent"
    assert switched["session_override"] == "agent"
    assert hosts.active_host(session_id="fresh") == "agent"
    # A second session still follows the persisted profile default.
    assert hosts.active_host(session_id="other") == "devbox"

    assert hosts.set_profile_default_host("agent") == "agent"
    assert hosts.profile_default_host() == "agent"
    assert hosts.active_host(session_id="other") == "agent"


def test_unknown_host_reports_choices_without_changing_state(machines):
    err = json.loads(change_host_tool("nope", session_id="sess-1"))
    assert "error" in err and "Unknown host" in err["error"]
    assert "agent" in err["error"] and "devbox" in err["error"]
    assert hosts.active_host(session_id="sess-1") == "agent"

    no_route = json.loads(change_host_tool("user", session_id="sess-1"))
    assert "error" in no_route and "Hermes Desktop" in no_route["error"]


def test_user_computer_route_is_a_switchable_host(machines):
    class _Route:
        descriptor = {"device_id": "dev1", "hostname": "MacBook", "os": "macos", "os_version": "macOS 15"}
        withdrawn = False

        def connected(self):
            return True

    token = bind_turn_route("chat-user", _Route())
    try:
        status = json.loads(change_host_tool(session_id="sess-user", task_id="chat-user"))
        assert [row["id"] for row in status["hosts"]] == ["agent", "user", "devbox"]
        user = status["hosts"][1]
        assert user["label"] == "MacBook" and "via Hermes Desktop" in user["target"]

        switched = json.loads(change_host_tool("user", session_id="sess-user", task_id="chat-user"))
        assert switched["current"] == "user" and switched["session_override"] == "user"
    finally:
        unbind_turn_route(token)


def test_dispatch_defaults_to_active_host_and_explicit_device_wins(machines):
    calls = []

    def call(args, kwargs):
        calls.append((dict(args), dict(kwargs)))
        return json.dumps({"ok": True})

    env_task = ssh_machine_env_key("devbox", "chat-1")
    try:
        hosts.set_session_host("devbox", session_id="sess-1")
        device_dispatch("terminal", {"command": "uname -a"},
                        {"task_id": "chat-1", "session_id": "sess-1"}, "tc-1", call)
        assert len(calls) == 1
        assert calls[0][0] == {"command": "uname -a"}  # device stripped before the handler
        assert calls[0][1]["task_id"] == env_task

        # An explicit device still decides, and the switch does not leak across sessions.
        calls.clear()
        device_dispatch("terminal", {"command": "uname -a", "device": "agent"},
                        {"task_id": "chat-1", "session_id": "sess-1"}, "tc-2", call)
        assert calls[0][1]["task_id"] == "chat-1"

        device_dispatch("terminal", {"command": "uname -a"},
                        {"task_id": "chat-2", "session_id": "sess-2"}, "tc-3", call)
        assert calls[1][1]["task_id"] == "chat-2"

        # A tool without a device parameter is never rewritten.
        calls.clear()
        device_dispatch("web_search", {"query": "hermes"},
                        {"task_id": "chat-1", "session_id": "sess-1"}, "tc-4", call)
        assert calls[0][0] == {"query": "hermes"}
        assert calls[0][1] == {"task_id": "chat-1", "session_id": "sess-1"}
    finally:
        clear_task_env_overrides(env_task)
        hosts.clear_session_host(session_id="sess-1")


def test_dispatch_follows_profile_default(machines):
    calls = []

    def call(args, kwargs):
        calls.append((dict(args), dict(kwargs)))
        return json.dumps({"ok": True})

    env_task = ssh_machine_env_key("devbox", "chat-default")
    hosts.set_profile_default_host("devbox")
    try:
        device_dispatch("read_file", {"path": "notes.txt"},
                        {"task_id": "chat-default", "session_id": "sess-default"}, "tc-1", call)
        assert calls[0][1]["task_id"] == env_task
    finally:
        clear_task_env_overrides(env_task)
        hosts.set_profile_default_host("agent")
