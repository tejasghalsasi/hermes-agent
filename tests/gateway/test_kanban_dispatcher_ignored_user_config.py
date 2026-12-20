"""The dispatcher's per-tick cap re-read must not pair config.yaml with the ignored view.

#162977: under ``--ignore-user-config`` / ``HERMES_IGNORE_USER_CONFIG=1`` the shared loaders
serve defaults (+ managed), while ``read_raw_config()`` still returns the user's file. Any
user-set, un-managed kanban cap then looked "lost" and ``refresh_caps`` rejected every tick,
so even a managed-overlay change never applied.
"""

from __future__ import annotations

import logging
import os
from unittest.mock import MagicMock

from gateway import kanban_watchers_dispatcher as kwd
from hermes_cli import kanban_db as kb
from hermes_cli.config import load_config


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    st = os.stat(path)
    os.utime(path, (st.st_atime, st.st_mtime + 5))  # loaders may cache by mtime


def _home(tmp_path, monkeypatch, user_text):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_IGNORE_USER_CONFIG", "1")
    cfg_path = home / "config.yaml"
    cfg_path.write_text(user_text, encoding="utf-8")
    return cfg_path


def test_a_managed_cap_change_applies_while_user_config_is_ignored(tmp_path, monkeypatch, caplog):
    managed = tmp_path / "managed"
    managed.mkdir()
    managed_cfg = managed / "config.yaml"
    managed_cfg.write_text("kanban:\n  max_in_progress: 1\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(managed))
    _home(tmp_path, monkeypatch, "kanban:\n  max_in_progress: 3\n  max_in_progress_per_profile: 2\n")

    settings = kwd._resolve_dispatcher_settings(load_config().get("kanban", {}), kb)
    assert settings.max_in_progress == 1
    dispatcher = kwd._KanbanDispatcher(MagicMock(), settings)
    caplog.set_level(logging.WARNING, logger=kwd.logger.name)

    _write(managed_cfg, "kanban:\n  max_in_progress: 4\n")
    dispatcher.refresh_caps(load_config)

    assert settings.max_in_progress == 4
    assert not [r for r in caplog.records if "cap re-read skipped" in r.getMessage()]


def test_an_ignored_user_cap_does_not_make_the_refresh_untrusted(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("HERMES_MANAGED_DIR", raising=False)
    _home(tmp_path, monkeypatch, "kanban:\n  max_in_progress: 3\n")
    settings = kwd._resolve_dispatcher_settings(load_config().get("kanban", {}), kb)
    dispatcher = kwd._KanbanDispatcher(MagicMock(), settings)
    before = (settings.max_spawn, settings.max_in_progress, settings.max_in_progress_per_profile)
    caplog.set_level(logging.WARNING, logger=kwd.logger.name)

    dispatcher.refresh_caps(load_config)

    assert (settings.max_spawn, settings.max_in_progress, settings.max_in_progress_per_profile) == before
    assert not [r for r in caplog.records if "cap re-read skipped" in r.getMessage()]
