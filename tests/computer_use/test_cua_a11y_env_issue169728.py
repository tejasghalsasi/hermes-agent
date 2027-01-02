"""#169728: cua-driver must know the graphical desktop, or at least not claim ScreenReaderEnabled."""
from __future__ import annotations

import sys
from unittest.mock import patch

import pytest

from tools.computer_use import cua_backend

pytestmark = pytest.mark.platforms("linux")

MODE = "CUA_DRIVER_RS_A11Y_ADVERTISE_MODE"


def _env(base_env, *, config=None):
    with patch("hermes_cli.config.load_config", return_value=config or {"computer_use": {}}):
        return cua_backend.cua_driver_child_env(base_env)


def test_missing_desktop_fails_safe_to_is_enabled_only(monkeypatch):
    if sys.platform != "linux":
        pytest.skip("Linux only")
    monkeypatch.setattr(cua_backend.sys, "platform", "linux")
    env = _env({"DISPLAY": ":1", "WAYLAND_DISPLAY": "wayland-1"})
    assert env[MODE] == "is_enabled_only"


def test_known_desktop_keeps_driver_desktop_default(monkeypatch):
    monkeypatch.setattr(cua_backend.sys, "platform", "linux")
    env = _env({"XDG_CURRENT_DESKTOP": "COSMIC", "DISPLAY": ":1"})
    assert MODE not in env


def test_explicit_env_or_config_mode_wins(monkeypatch):
    monkeypatch.setattr(cua_backend.sys, "platform", "linux")
    assert _env({MODE: "all"})[MODE] == "all"
    env = _env({}, config={"computer_use": {"a11y_advertise_mode": "all"}})
    assert env[MODE] == "all"
    env = _env({"XDG_CURRENT_DESKTOP": "COSMIC"},
               config={"computer_use": {"a11y_advertise_mode": "is_enabled_only"}})
    assert env[MODE] == "is_enabled_only"


def test_missing_vars_are_filled_from_user_systemd_environment(monkeypatch):
    monkeypatch.setattr(cua_backend.sys, "platform", "linux")
    monkeypatch.setattr("hermes_cli.gateway_runtime_service.desktop_session_environment",
                        lambda *a, **k: {
                            "XDG_CURRENT_DESKTOP": "COSMIC",
                            "XDG_SESSION_DESKTOP": "COSMIC",
                            "DESKTOP_SESSION": "COSMIC",
                            "WAYLAND_DISPLAY": "wayland-1",
                            "DISPLAY": ":1",
                        }, raising=False)
    env = _env({"XDG_RUNTIME_DIR": "/run/user/1000", "DISPLAY": ":9"})
    assert env["XDG_CURRENT_DESKTOP"] == "COSMIC"
    assert env["WAYLAND_DISPLAY"] == "wayland-1"
    assert env["DISPLAY"] == ":9"  # already set: never overwritten
    assert MODE not in env


def test_non_linux_does_not_inject_desktop_mode(monkeypatch):
    monkeypatch.setattr(cua_backend.sys, "platform", "darwin")  # os-marker: ok — host-independent non-Linux guard check
    env = _env({})
    assert MODE not in env
