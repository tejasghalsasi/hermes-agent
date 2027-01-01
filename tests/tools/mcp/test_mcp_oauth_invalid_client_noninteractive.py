"""A non-interactive refresh refused as ``invalid_client`` must not delete the cached registration.

The SDK answers a dead client by registering a new dynamic client and walking the flow to the
authorization redirect gate, which in a background context raises ``OAuthNonInteractiveError``:
one poisoned client file and one ``/register`` POST per parked retry, while the refresh token stays
bound to the old client. The provider raises the boundary error before poisoning instead, so the
retry is bounded and the cached registration survives for an interactive ``hermes mcp login``.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from tests.tools.mcp.fixtures import RunningFakeOAuthServer, reset_mcp_state
from tools.mcp.auth import HermesTokenStorage, OAuthNonInteractiveError, suppress_interactive_oauth
from tools.mcp.auth import coordinator
from tools.mcp.connection import sdk_httpx
from tools.mcp.errors import _classify_mcp_failure

pytest.importorskip("mcp.client.auth.oauth2")
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken


@pytest.fixture(autouse=True)
def _clean_mcp():
    with reset_mcp_state():
        yield


def _token(access: str, refresh: str) -> OAuthToken:
    return OAuthToken(access_token=access, refresh_token=refresh, token_type="Bearer", expires_in=3600)


class _SignedIn:
    """A stored, expired sign-in against a loopback authorization server that is also the resource."""

    def __init__(self, home, srv, monkeypatch) -> None:
        self.srv, self.url = srv, f"{srv.issuer}/mcp"
        self.storage = HermesTokenStorage("srv", hermes_home=home.path)
        self.storage.bind_issuer(srv.issuer)
        asyncio.run(self.storage.set_client_info(OAuthClientInformationFull(
            client_id="fake-client-1", redirect_uris=["http://127.0.0.1:1/callback"], token_endpoint_auth_method="none")))
        asyncio.run(self.storage.set_tokens(_token("A1", "R1")))
        payload = json.loads(self.storage._tokens_path().read_text(encoding="utf-8"))
        self.storage._tokens_path().write_text(json.dumps({**payload, "expires_at": 1.0, "expires_in": 1}), encoding="utf-8")
        with suppress_interactive_oauth():
            self.provider = coordinator.get_manager().get_or_build_provider("srv", self.url, {})
        self.skew = 0.0
        monkeypatch.setattr(coordinator, "time", SimpleNamespace(time=time.time, monotonic=lambda: 100.0 + self.skew))
        self.error = None

    def get(self) -> list[str]:
        """One resource request; returns the request paths seen on the wire."""
        seen = len(self.srv.config.requests)

        async def _get() -> None:
            async with sdk_httpx().AsyncClient(auth=self.provider) as client:
                await client.get(self.url)

        try:
            with suppress_interactive_oauth():
                asyncio.run(_get())
        except Exception as exc:
            self.error = exc
        return [r["path"] for r in self.srv.config.requests[seen:]]


def test_non_interactive_invalid_client_refresh_keeps_the_cached_client(hermes_home, monkeypatch) -> None:
    with RunningFakeOAuthServer() as srv:
        srv.config.require_bearer = True
        signed_in = _SignedIn(hermes_home, srv, monkeypatch)
        srv.config.refresh_rejection = (400, "invalid_client")

        paths = signed_in.get()

        assert isinstance(signed_in.error, OAuthNonInteractiveError), signed_in.error
        assert _classify_mcp_failure(signed_in.error) == "permanent"
        assert "/token" in paths
        assert "/register" not in paths
        token_posts = [r for r in srv.config.requests if r["path"] == "/token" and r["method"] == "POST"]
        assert [(r["body"].get("grant_type"), r["body"].get("client_id")) for r in token_posts] == [
            ("refresh_token", "fake-client-1")]
        client_path = signed_in.storage._client_info_path()
        assert client_path.exists()
        assert not client_path.with_name(client_path.name + ".bak").exists()
        assert signed_in.provider.context.client_info is not None
        assert signed_in.provider.context.client_info.client_id == "fake-client-1"
