"""GET /api/env reports a provider credential-pool entry beside the .env is_set flag (#181184).

A key added with ``hermes auth add`` is stored in auth.json ``credential_pool.<provider>``,
not in ``.env``. The Desktop Providers page reads ``GET /api/env``, so an .env-only
``is_set`` showed such a provider as unconfigured. Each row now carries
``credential_pool``: True when the provider is the slug of an explicit credential-pool
slice (manual add, device code, PKCE), while ``is_set`` keeps its .env-only meaning and
ambient borrowed sources stay excluded.
"""

import json

from fastapi.testclient import TestClient

import hermes_cli.config as _cfg_mod
import hermes_cli.web_server_messaging as _web_server_messaging
from hermes_cli.web_server import _SESSION_TOKEN, app
from hermes_constants import get_hermes_home

client = TestClient(app)
HEADERS = {"X-Hermes-Session-Token": _SESSION_TOKEN}


def _rows(monkeypatch, auth_payload):
    monkeypatch.setattr(_cfg_mod, "load_env", dict)
    monkeypatch.setattr(_web_server_messaging, "_channel_managed_env_keys", lambda: set())
    (get_hermes_home() / "auth.json").write_text(json.dumps(auth_payload))
    resp = client.get("/api/env", headers=HEADERS)
    assert resp.status_code == 200
    return resp.json()


def test_explicit_pool_entry_is_reported_without_an_env_value(monkeypatch):
    rows = _rows(monkeypatch, {
        "version": 1,
        "credential_pool": {"openrouter": [{"source": "manual", "access_token": "sk-or-x"}]},
    })
    row = rows["OPENROUTER_API_KEY"]
    assert row["is_set"] is False
    assert row["credential_pool"] is True


def test_env_value_alone_does_not_set_the_pool_flag(monkeypatch):
    monkeypatch.setattr(_cfg_mod, "load_env", lambda: {"OPENROUTER_API_KEY": "sk-or-env"})
    monkeypatch.setattr(_web_server_messaging, "_channel_managed_env_keys", lambda: set())
    resp = client.get("/api/env", headers=HEADERS)
    assert resp.status_code == 200
    row = resp.json()["OPENROUTER_API_KEY"]
    assert row["is_set"] is True
    assert row["credential_pool"] is False


def test_borrowed_ambient_pool_entry_does_not_count(monkeypatch):
    rows = _rows(monkeypatch, {
        "version": 1,
        "credential_pool": {"openrouter": [{"source": "gh_cli", "access_token": "gho-x"}]},
    })
    row = rows["OPENROUTER_API_KEY"]
    assert row["is_set"] is False
    assert row["credential_pool"] is False
