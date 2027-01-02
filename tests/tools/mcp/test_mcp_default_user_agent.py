"""Remote MCP HTTP clients carry Hermes' User-Agent unless configured headers set one."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from tools.mcp import connection, transport
from tools.mcp.auth.request_headers import _default_auth_request_user_agent

URL = "https://mcp.kombo.co/mcp"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        (None, _default_auth_request_user_agent()),
        ({}, _default_auth_request_user_agent()),
        ({"X-Trace": "1"}, _default_auth_request_user_agent()),
        ({"User-Agent": "Configured/1"}, "Configured/1"),
        ({"user-agent": "Configured/2"}, "Configured/2"),
        ({"USER-AGENT": "Configured/3"}, "Configured/3"),
    ],
)
async def test_build_mcp_http_client_defaults_user_agent_and_keeps_configured(monkeypatch, headers, expected):
    monkeypatch.setattr(transport, "_mcp_proxy_mounts", lambda *a, **k: None)
    original = dict(headers) if headers is not None else None

    async with transport._build_mcp_http_client(
        httpx,
        URL,
        headers=headers,
        timeout=httpx.Timeout(5.0),
        ssl_verify=True,
        client_cert=None,
    ) as client:
        assert client.headers.get_list("user-agent") == [expected]
        assert not client.headers.get("user-agent", "").startswith("python-httpx/")
    if original is not None:
        assert headers == original  # identity digest/config headers are not mutated


@pytest.mark.asyncio
async def test_streamable_http_and_sse_transports_get_default_and_respect_configured_ua(monkeypatch):
    monkeypatch.setattr(transport, "_mcp_proxy_mounts", lambda *a, **k: None)
    monkeypatch.setattr(connection, "sdk_httpx", lambda: httpx)
    seen: dict[str, list[str]] = {"streamable": [], "sse": []}

    @asynccontextmanager
    async def fake_streamable(url, *, http_client=None, max_sse_event_size=None):
        seen["streamable"].append(http_client.headers.get("user-agent"))
        yield ("read", "write", None)

    @asynccontextmanager
    async def fake_sse(url, *, headers=None, timeout=None, sse_read_timeout=None, httpx_client_factory=None, auth=None):
        client = httpx_client_factory(headers=headers, timeout=httpx.Timeout(5.0), auth=auth)
        seen["sse"].append(client.headers.get("user-agent"))
        async with client:
            yield ("read", "write")

    monkeypatch.setattr(connection, "streamable_http_client", fake_streamable)
    monkeypatch.setattr(connection, "sse_client", fake_sse)
    task = SimpleNamespace(name="remote", _config=None, _http_rejection={})

    for headers in ({}, {"X-Trace": "1"}):
        async with connection.MCPServerTask._streamable_http_transport(
            task, URL, dict(headers), 30.0, True, None, None, False, set()
        ):
            pass
    for headers in ({}, {"user-agent": "Configured/2"}):
        async with connection.MCPServerTask._sse_transport(
            task, URL, dict(headers), 30.0, True, None, None, False
        ):
            pass

    default = _default_auth_request_user_agent()
    assert seen["streamable"] == [default, default]
    assert seen["sse"] == [default, "Configured/2"]
