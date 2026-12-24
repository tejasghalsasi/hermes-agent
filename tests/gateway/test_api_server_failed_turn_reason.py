"""GET /api/sessions/{id}/messages carries the stored reason of a failed turn."""

from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer
import pytest

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from hermes_constants import get_hermes_home
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_seed import seed_messages, seed_session

ERROR = "HTTP 401: invalid api key"
SURFACE = {
    "layer": "auth",
    "code": "auth",
    "retryable": False,
    "provider": "example",
    "model": "example-model",
}
FAILED_NOTICE = "Your request was not processed. Send it again if you still want me to carry it out."


def _row(role: str, content, **extra) -> dict:
    row = {"id": 1, "session_id": "s1", "role": role, "content": content}
    row.update(extra)
    return row


@pytest.fixture
def session_db(tmp_path, api_store):
    db = open_persistence(profile_scope(home=tmp_path))
    api_store(db)
    try:
        yield db
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            close()


@pytest.fixture
def adapter(session_db):
    adapter = APIServerAdapter(PlatformConfig(enabled=True))
    adapter._home_stores[str(get_hermes_home())] = session_db
    yield adapter
    adapter._close_cached_session_dbs()


def _messages_app(adapter: APIServerAdapter):
    from aiohttp import web

    app = web.Application()
    app.router.add_get(
        "/api/sessions/{session_id}/messages", adapter._handle_session_messages
    )
    app.router.add_get(
        "/api/sessions/{session_id}/messages/{message_id}", adapter._handle_session_message
    )
    return app


class TestMessageResponseFailedTurn:
    def test_failed_turn_row_exposes_stored_reason(self):
        payload = APIServerAdapter._message_response(
            _row(
                "assistant",
                FAILED_NOTICE,
                display_kind="failed_turn",
                display_metadata={"error": ERROR, "error_surface": SURFACE, "internal_note": "x"},
            )
        )

        assert payload["display_kind"] == "failed_turn"
        assert payload["error"] == ERROR
        assert payload["error_surface"] == SURFACE
        assert "internal_note" not in payload
        assert "display_metadata" not in payload

    def test_other_rows_never_expose_display_metadata(self):
        payload = APIServerAdapter._message_response(
            _row(
                "user",
                "hello",
                display_kind="notice",
                display_metadata={"error": ERROR, "error_surface": SURFACE, "notice": "hi"},
            )
        )

        assert "error" not in payload
        assert "error_surface" not in payload
        assert "display_metadata" not in payload

    def test_failed_turn_without_metadata_adds_no_reason(self):
        missing = APIServerAdapter._message_response(
            _row("assistant", FAILED_NOTICE, display_kind="failed_turn")
        )
        non_dict = APIServerAdapter._message_response(
            _row("assistant", FAILED_NOTICE, display_kind="failed_turn", display_metadata=["error"])
        )

        for payload in (missing, non_dict):
            assert payload["display_kind"] == "failed_turn"
            assert "error" not in payload
            assert "error_surface" not in payload

    def test_failed_turn_keeps_only_the_two_client_fields(self):
        payload = APIServerAdapter._message_response(
            _row(
                "assistant",
                FAILED_NOTICE,
                display_kind="failed_turn",
                display_metadata={"error": ERROR, "error_surface": SURFACE},
            )
        )

        assert payload["error"] == ERROR
        assert payload["error_surface"] == SURFACE


class TestMessagesEndpointFailedTurn:
    @pytest.mark.asyncio
    async def test_messages_endpoint_returns_failed_turn_reason(self, adapter, session_db):
        sid = seed_session(session_db, "failed-turn-session", "api_server")
        seed_messages(
            session_db,
            sid,
            {"role": "user", "content": "run the report"},
            {
                "role": "assistant",
                "content": FAILED_NOTICE,
                "display_kind": "failed_turn",
                "display_metadata": {"error": ERROR, "error_surface": SURFACE},
            },
        )

        async with TestClient(TestServer(_messages_app(adapter))) as client:
            response = await client.get(f"/api/sessions/{sid}/messages")
            assert response.status == 200
            messages = (await response.json())["data"]

            assert len(messages) == 2
            assert "error" not in messages[0]
            failed = messages[1]
            assert failed["display_kind"] == "failed_turn"
            assert failed["error"] == ERROR
            assert failed["error_surface"] == SURFACE

            message_id = failed["id"]
            single = await client.get(f"/api/sessions/{sid}/messages/{message_id}")
            assert single.status == 200
            payload = (await single.json())["data"]
            assert payload["error"] == ERROR
            assert payload["error_surface"] == SURFACE
