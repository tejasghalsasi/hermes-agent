"""#170046: routine auth.json pool bookkeeping must not invalidate the provider catalog fingerprint."""
from __future__ import annotations

import json
import os

import pytest

from hermes_cli import models


def _state(monkeypatch, tmp_path, *, volatile: bool = False, token: str = "token-a", extra_entry: bool = False):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    auth = {
        "version": 1,
        "updated_at": "2026-12-14T21:00:00+00:00" if not volatile else "2026-12-14T21:05:00+00:00",
        "active_provider": "copilot" if not volatile else "anthropic",
        "credential_pool": {
            "copilot": [{
                "id": "primary",
                "access_token": token,
                "refresh_token": "refresh-a",
                "request_count": 1 if not volatile else 47,
                "last_status": "ok" if not volatile else "exhausted",
                "last_status_at": 100.0 if not volatile else 200.0,
                "last_error_code": None if not volatile else 429,
                "last_error_message": None if not volatile else "rate limited",
                "last_error_reason": None if not volatile else "rate_limit",
                "last_error_reset_at": None if not volatile else 999.0,
                "last_auth_error": None if not volatile else {"message": "quarantined"},
                "status_cleared_at": None if not volatile else 250.0,
                "model_cooldowns": None if not volatile else {"gpt-5.4": 999.0},
                "failure_reason": None if not volatile else "rate_limit",
                "cooldown_kind": None if not volatile else "short",
                "transient_strikes": 0 if not volatile else 2,
                "transient_at": None if not volatile else 210.0,
            }],
        },
        "providers": {},
    }
    if extra_entry:
        auth["credential_pool"]["copilot"].append({"id": "backup", "access_token": "token-b", "refresh_token": "refresh-b"})
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(auth), encoding="utf-8")
    os.utime(path, ns=(1_700_000_000_000_000_000 + (123 if volatile else 0),) * 2)
    return path


def test_volatile_pool_bookkeeping_keeps_fingerprint(monkeypatch, tmp_path):
    _state(monkeypatch, tmp_path)
    before = models._credential_fingerprint("copilot")
    _state(monkeypatch, tmp_path, volatile=True)
    after = models._credential_fingerprint("copilot")
    assert after == before


def test_real_credential_changes_still_invalidate(monkeypatch, tmp_path):
    _state(monkeypatch, tmp_path)
    base = models._credential_fingerprint("copilot")
    _state(monkeypatch, tmp_path, token="token-rotated")
    assert models._credential_fingerprint("copilot") != base
    _state(monkeypatch, tmp_path, extra_entry=True)
    assert models._credential_fingerprint("copilot") != base


def test_unreadable_auth_store_falls_back_without_crashing(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    path = tmp_path / "auth.json"
    path.write_text("{not json", encoding="utf-8")
    first = models._credential_fingerprint("copilot")
    path.write_text("{still not json", encoding="utf-8")
    os.utime(path, ns=(1_700_000_100_000_000_000,) * 2)
    assert models._credential_fingerprint("copilot") != first
