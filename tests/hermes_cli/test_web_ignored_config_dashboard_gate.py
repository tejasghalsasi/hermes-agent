"""The dashboard app refuses mutating ``/api/`` routes under ``--ignore-user-config``.

A gateway started with the flag (or the Webapp it mounts) serves the dashboard API on its
token-gated listener. Its settings routes must not reach their handlers: their pages show the
built-in defaults view, and a save would either fail obscurely at the config backend or write
another file (``.env``, provider-owned files) before the config write is refused. The clients'
non-settings POSTs (tickets, uploads, voice, file operations, plugin reconcile, UI preferences)
still answer normally.
"""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

from hermes_cli import web_server


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_IGNORE_USER_CONFIG", raising=False)
    return home


@pytest.fixture
def client(home, monkeypatch):
    monkeypatch.setenv("HERMES_IGNORE_USER_CONFIG", "1")
    monkeypatch.setattr(web_server.app.state, "auth_required", False, raising=False)
    monkeypatch.setattr(web_server.app.state, "ui_surface", "webapp", raising=False)
    monkeypatch.setattr(web_server.app.state, "bound_host", None, raising=False)
    client = TestClient(web_server.app, raise_server_exceptions=False)
    client.headers[web_server._SESSION_HEADER_NAME] = web_server._SESSION_TOKEN
    try:
        yield client
    finally:
        client.close()


@pytest.mark.parametrize("method,path,kwargs", [
    ("put", "/api/config", {"json": {"config": {}}}),
    ("put", "/api/config/raw", {"json": {"yaml_text": "display: {}\n"}}),
    ("put", "/api/env", {"json": {"key": "TEST_KEY", "value": "x"}}),
    ("delete", "/api/env", {"json": {"key": "TEST_KEY"}}),
    ("post", "/api/mcp/servers", {"json": {"name": "srv", "command": "true"}}),
    ("put", "/api/mcp/servers", {"json": {"servers": {}}}),
    ("delete", "/api/mcp/servers/srv", {}),
    ("post", "/api/mcp/catalog/install", {"json": {}}),
    ("put", "/api/memory/providers/nope/config", {"json": {"values": {}}}),
    ("post", "/api/memory/providers/nope/setup", {"json": {"values": {}}}),
    ("put", "/api/dashboard/theme", {"json": {"name": "default"}}),
    ("put", "/api/dashboard/font", {"json": {"font": "theme"}}),
    ("put", "/api/dashboard/plugin-providers", {"json": {}}),
    ("put", "/api/delegation/backend", {"json": {"backend": "default"}}),
    ("post", "/api/model/set", {"json": {"scope": "main", "provider": "auto", "model": "x"}}),
    ("put", "/api/model/moa", {"json": {}}),
    ("put", "/api/tools/toolsets/web", {"json": {"enabled": True}}),
    ("put", "/api/tools/toolsets/web/env", {"json": {"env": {}}}),
    ("put", "/api/tools/terminal/backend", {"json": {"backend": "local"}}),
    ("post", "/api/ops/hooks", {"json": {}}),
    ("put", "/api/shared-metrics/consent", {"json": {"enabled": False, "send": False}}),
    ("put", "/api/skills/toggle", {"json": {"name": "x", "enabled": False}}),
    ("put", "/api/profiles/default/soul", {"json": {"content": "x"}}),
    ("put", "/api/profiles/default/model", {"json": {"provider": "auto", "model": "x"}}),
    ("post", "/api/profiles", {"json": {"name": "new"}}),
    ("post", "/api/webhooks/enable", {}),
    ("post", "/api/ops/config-migrate", {}),
    ("post", "/api/ops/import", {"json": {"archive": "/tmp/nope.tar.gz"}}),
    ("post", "/api/dashboard/agent-plugins/install", {"json": {"identifier": "x"}}),
    ("post", "/api/hermes/update/channel", {"json": {"channel": "stable"}}),
    ("post", "/api/webapp-access/start", {"json": {}}),
])
def test_settings_routes_are_refused_with_a_clear_409(client, method, path, kwargs):
    response = client.request(method.upper(), path, **kwargs)
    assert response.status_code == 409, f"{method.upper()} {path}: {response.status_code} {response.text}"
    detail = response.json()["detail"]
    assert "config.yaml is ignored" in detail
    assert "--ignore-user-config" in detail


def test_refused_save_leaves_no_partial_file_writes(client, home):
    original = "display:\n  compact: false\n"
    (home / "config.yaml").write_text(original, encoding="utf-8")
    assert client.put("/api/config", json={"config": {"display": {"compact": True}}}).status_code == 409
    assert (home / "config.yaml").read_text(encoding="utf-8") == original

    assert client.put("/api/env", json={"key": "TEST_KEY", "value": "x"}).status_code == 409
    assert not (home / ".env").exists()

    assert client.post("/api/memory/providers/nope/setup", json={"values": {"secret": "x"}}).status_code == 409
    assert not (home / "nope").exists()


def test_the_gate_is_off_without_the_flag(client, home, monkeypatch):
    monkeypatch.delenv("HERMES_IGNORE_USER_CONFIG", raising=False)
    response = client.put("/api/config", json={"config": {"display": {"compact": True}}})
    assert response.status_code == 200, response.text
    assert (home / "config.yaml").exists()


def test_unauthenticated_mutation_still_gets_auth_first(client):
    client.headers.pop(web_server._SESSION_HEADER_NAME)
    assert client.put("/api/config", json={"config": {}}).status_code == 401


def test_config_backend_ignored_refusal_maps_to_409():
    """A config backend refusal that still reaches a route is a clear 409, not a 500."""
    from hermes_cli.config_backend import ConfigIgnoredError
    from hermes_cli.web_routers._common import config_refusal_http

    refusal = config_refusal_http(ConfigIgnoredError())
    assert refusal is not None
    assert refusal.status_code == 409
    assert "--ignore-user-config" in str(refusal.detail)


# ── Exemptions: each answers through its real handler, not 409 ─────────────────

def test_ticket_routes_answer_under_the_flag(client, home, monkeypatch):
    socket_ticket = client.post("/api/webapp/socket-ticket", params={"socket": "gateway"})
    assert socket_ticket.status_code == 200
    assert socket_ticket.json()["ticket"]

    window_ticket = client.post("/api/webapp/window-ticket")
    assert window_ticket.status_code == 200
    assert window_ticket.json()["ticket"]

    managed = home / "managed"
    managed.mkdir()
    target = managed / "report.md"
    target.write_text("hello", encoding="utf-8")
    monkeypatch.setenv("HERMES_DASHBOARD_FILES_ROOT", str(managed))
    file_ticket = client.post("/api/files/ticket", json={"route": "download", "path": str(target)})
    assert file_ticket.status_code == 200
    assert file_ticket.json()["ticket"]


def test_auth_ws_ticket_answers_under_the_flag(client, monkeypatch):
    from types import SimpleNamespace

    import hermes_cli.dashboard_auth.routes as auth_routes

    monkeypatch.setattr(auth_routes, "_require_session",
                        lambda request: SimpleNamespace(user_id="u", provider="p", issuer=""))
    response = client.post("/api/auth/ws-ticket")
    assert response.status_code == 200
    assert response.json()["ticket"]


def test_chat_uploads_answer_and_stage_files(client, home):
    staged = client.post("/api/chat/file-upload", files={"file": ("note.txt", b"hello", "text/plain")})
    assert staged.status_code == 200
    assert staged.json()["ok"] is True
    assert (home / "uploads").is_dir() and list((home / "uploads").iterdir())

    image = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
    pasted = client.post("/api/chat/image-upload", json={"data_url": f"data:image/png;base64,{image}",
                                                         "filename": "clip.png"})
    assert pasted.status_code == 200
    assert pasted.json()["ok"] is True

    media = client.post("/api/chat/media-upload", json={
        "data_url": "data:audio/wav;base64," + base64.b64encode(b"RIFF0000WAVEfmt ").decode(),
        "filename": "clip.wav",
    })
    assert media.status_code == 200
    assert media.json()["ok"] is True


def test_voice_routes_reach_their_handlers(client):
    # Each answer is the handler's own validation/business response, never the gate's 409.
    assert client.post("/api/audio/transcribe", json={"data_url": "nope"}).status_code == 400
    assert client.post("/api/audio/speak", json={"text": ""}).status_code == 400
    assert client.post("/api/audio/tts-lease", json={"lease": "", "active": True}).status_code == 400
    assert client.post("/api/audio/stt-lease", json={"lease": "", "active": False}).status_code == 400
    live = client.post("/api/audio/voice-live/session", json={"engine": "bogus"})
    assert live.status_code == 400 and "unknown live voice engine" in live.json()["detail"]
    assert client.post("/api/audio/voice-live/release", json={"engine": "gpt-live", "release_id": ""}).status_code == 200


def test_desktop_plugin_reconcile_answers_under_the_flag(client, monkeypatch):
    from hermes_cli.web_routers import desktop_plugins

    calls = []
    monkeypatch.setattr(desktop_plugins, "reconcile_desktop_halves_report",
                        lambda root, desktop_root: calls.append((root, desktop_root)) or {"touched": [], "refused": []})
    response = client.post("/api/desktop-plugins/reconcile")
    assert response.status_code == 200
    assert response.json() == {"touched": [], "refused": []}
    assert calls


def test_ui_preferences_patch_answers_and_writes_its_own_store(client, home):
    response = client.patch("/api/ui-preferences", json={"values": {"hermes-desktop-mode-v1": "dark"}})
    assert response.status_code == 200
    assert response.json()["values"] == {"hermes-desktop-mode-v1": "dark"}
    store = json.loads((home / "ui-preferences.json").read_text(encoding="utf-8"))
    assert store["values"] == {"hermes-desktop-mode-v1": "dark"}


def test_file_operations_answer_under_the_flag(client, home, monkeypatch):
    managed = home / "managed"
    managed.mkdir()
    monkeypatch.setenv("HERMES_DASHBOARD_FILES_ROOT", str(managed))
    written = client.post("/api/fs/write-text", json={"path": str(managed / "note.md"), "content": "ok"})
    assert written.status_code == 200
    assert (managed / "note.md").read_text(encoding="utf-8") == "ok"
    renamed = client.post("/api/fs/rename", json={"path": str(managed / "note.md"), "name": "note2.md"})
    assert renamed.status_code == 200
    assert (managed / "note2.md").read_text(encoding="utf-8") == "ok"
