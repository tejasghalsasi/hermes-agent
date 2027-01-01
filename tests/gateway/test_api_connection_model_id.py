"""Unsloth connection-scoped model IDs must survive the API server's model parsing (#181556)."""
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from hermes_constants import get_hermes_home
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_read import session_row
from tests.fixtures.storage_seed import seed_session

MODEL = "connection::qe-gl-262k-64934e2f6c61ba4b270cf5a7"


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
    return adapter


def _session_app(adapter):
    app = web.Application()
    app.router.add_post("/api/sessions", adapter._handle_create_session)
    app.router.add_post("/api/sessions/{session_id}/model", adapter._handle_session_model_lock)
    return app


def test_split_provider_prefixed_model_keeps_connection_namespace():
    assert APIServerAdapter._split_provider_prefixed_model(MODEL) == ("", MODEL)
    # Provider-prefixed models still split as before.
    assert APIServerAdapter._split_provider_prefixed_model("openrouter::gpt-x") == ("openrouter", "gpt-x")


@pytest.mark.asyncio
async def test_create_session_keeps_connection_scoped_model_id(adapter):
    app = _session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        response = await cli.post("/api/sessions", json={"model": MODEL})
        assert response.status == 201, await response.text()
        payload = await response.json()
        assert payload["session"]["model"] == MODEL


@pytest.mark.asyncio
async def test_session_model_lock_keeps_connection_scoped_model_id(adapter, session_db):
    session_id = seed_session(session_db, "connection-model-lock", "api_server")
    app = _session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        response = await cli.post(
            f"/api/sessions/{session_id}/model",
            json={"model": MODEL, "require_model_lock": True},
        )
        assert response.status == 200, await response.text()
        payload = await response.json()

    assert payload["runtime"]["model"] == MODEL
    assert payload["runtime"]["requested"]["model"] == MODEL
    assert session_row(session_db, session_id)["model"] == MODEL
