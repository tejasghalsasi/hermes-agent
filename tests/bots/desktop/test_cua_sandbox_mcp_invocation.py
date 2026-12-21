"""The sandbox cua-driver MCP invocation must come from the sandbox driver's own manifest.

cua-driver 0.77.0 changed plain ``mcp`` to four packed tools; the full 66-tool list needs
``mcp --legacy-mcp``, which its manifest advertises. Hardcoding ``mcp --no-overlay`` in the
sandbox path silently left Hermes with the packed capability set (no foreground input, no
element clicks). Older drivers have no such flag and must keep the old command.
"""
from __future__ import annotations

import json
import subprocess

from bots.desktop import sandbox_host
from terminal_backends import streams


class _FakeSandbox:
    _docker_exe = "docker"
    _container_id = "c0ffee"

    def get_temp_dir(self):
        return "/tmp"


def _wire(monkeypatch, *, manifest=None, manifest_rc=0, version=None, version_rc=0, manifest_error=None):
    env = _FakeSandbox()
    calls = []

    def run_in(env_arg, argv, *, child_env=None, user=None, timeout=None, stdin=None, **_kw):
        calls.append({"argv": list(argv), "child_env": child_env, "user": user, "stdin": stdin})
        if list(argv) == ["cua-driver", "manifest"]:
            if manifest_error is not None:
                raise manifest_error
            body = "" if manifest is None else (manifest if isinstance(manifest, str) else json.dumps(manifest))
            return subprocess.CompletedProcess(argv, manifest_rc, body.encode(), b"")
        if list(argv) == ["cua-driver", "--version"]:
            body = "" if version is None else version
            return subprocess.CompletedProcess(argv, version_rc, body.encode(), b"")
        return subprocess.CompletedProcess(argv, 1, b"", b"")

    monkeypatch.setattr(sandbox_host, "_user_for", lambda e: "pn")
    monkeypatch.setattr(streams, "run_in", run_in)
    monkeypatch.setattr(streams, "exec_prefix", lambda e, *, user=None, interactive=True:
                        ["docker", "exec", "-i", "-u", user, e._container_id])
    return env, calls


def _invocation(monkeypatch, **kw):
    env, calls = _wire(monkeypatch, **kw)
    command, args = sandbox_host.cua_mcp_invocation(env, "p1", {"DISPLAY": ":20"})
    assert command == "docker"
    return args[-1], calls


def test_manifest_legacy_mcp_args_drive_the_sandbox_invocation(monkeypatch):
    script, calls = _invocation(monkeypatch, manifest={
        "binary_version": "0.77.0",
        "mcp_invocation": {"command": "cua-driver", "args": ["mcp", "--legacy-mcp"]},
    })
    assert script.endswith("exec cua-driver mcp --legacy-mcp --no-overlay")
    probe = calls[0]
    assert probe["argv"] == ["cua-driver", "manifest"]
    assert probe["child_env"] == {"DISPLAY": ":20"}
    assert probe["user"] == "pn"
    assert probe["stdin"] == b""  # EOF: older drivers can block reading stdin on an unknown verb


def test_old_manifest_invocation_is_unchanged(monkeypatch):
    script, calls = _invocation(monkeypatch, manifest={
        "binary_version": "0.76.3",
        "mcp_invocation": {"command": "cua-driver", "args": ["mcp"]},
    })
    assert script.endswith("exec cua-driver mcp --no-overlay")
    assert [c["argv"] for c in calls] == [["cua-driver", "manifest"]]


def test_manifest_path_command_replaces_the_bare_driver_name(monkeypatch):
    script, _calls = _invocation(monkeypatch, manifest={
        "binary_version": "0.77.0",
        "mcp_invocation": {"command": "/opt/cua/bin/cua-driver", "args": ["mcp", "--legacy-mcp"]},
    })
    assert script.endswith("exec /opt/cua/bin/cua-driver mcp --legacy-mcp --no-overlay")


def test_missing_manifest_on_old_driver_keeps_the_old_invocation(monkeypatch):
    script, calls = _invocation(monkeypatch, manifest=None, manifest_rc=1,
                                version="cua-driver 0.76.8", version_rc=0)
    assert script.endswith("exec cua-driver mcp --no-overlay")
    assert [c["argv"] for c in calls] == [["cua-driver", "manifest"], ["cua-driver", "--version"]]


def test_missing_manifest_on_0_77_adds_legacy_mcp(monkeypatch):
    script, _calls = _invocation(monkeypatch, manifest=None, manifest_rc=1,
                                 version="cua-driver 0.77.0", version_rc=0)
    assert script.endswith("exec cua-driver mcp --legacy-mcp --no-overlay")


def test_manifest_without_invocation_uses_its_reported_version(monkeypatch):
    script, calls = _invocation(monkeypatch, manifest={"binary_version": "0.77.0"})
    assert script.endswith("exec cua-driver mcp --legacy-mcp --no-overlay")
    assert [c["argv"] for c in calls] == [["cua-driver", "manifest"]]


def test_malformed_manifest_args_fall_back_without_crashing(monkeypatch):
    script, _calls = _invocation(monkeypatch, manifest={
        "binary_version": "0.76.3",
        "mcp_invocation": {"command": "cua-driver", "args": "mcp"},
    })
    assert script.endswith("exec cua-driver mcp --no-overlay")


def test_manifest_probe_error_falls_back_to_the_old_invocation(monkeypatch):
    script, _calls = _invocation(monkeypatch, manifest_error=OSError("no docker"))
    assert script.endswith("exec cua-driver mcp --no-overlay")
