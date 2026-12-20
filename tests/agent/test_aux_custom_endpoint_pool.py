"""A custom endpoint on the main runtime's host must not mutate the main runtime's credential pool.

OpenCode Zen (``/zen/v1``) and OpenCode Go (``/zen/go/v1``) share ``opencode.ai`` but are different
products with different billing. An auxiliary task on a custom Zen route that fails must not bench
the main Go pool's matching key, nor advance its unmatched-rotation streak with a distinct key.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import openai
import pytest

from agent.auxiliary_client import async_call_llm, call_llm
from agent.credential_pool import CredentialPool, PooledCredential as Key

_MESSAGES = [{"role": "user", "content": "hi"}]
_ZEN = "https://opencode.ai/zen/v1"
_GO = "https://opencode.ai/zen/go/v1"


def _ok():
    from types import SimpleNamespace

    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="fallback"))])


def _wire(handle, *, key, url=_ZEN, is_async=False):
    if is_async:
        return openai.AsyncOpenAI(api_key=key, base_url=url, max_retries=0,
                                  http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    return openai.OpenAI(api_key=key, base_url=url, max_retries=0,
                         http_client=httpx.Client(transport=httpx.MockTransport(handle)))


def _routed_call(clients, *, provider, is_async, pool, **call_kw):
    """``call_llm`` on ``provider`` whose client builds return ``clients`` in turn; fallback answers."""
    builds, fallback = iter(clients), MagicMock(base_url="https://api.example.com/v1")
    fallback.chat.completions.create = (AsyncMock if is_async else MagicMock)(return_value=_ok())
    with patch.multiple(
        "agent.auxiliary_client", _resolve_task_provider_model=lambda *_a: (provider, "fast-1", None, None, None),
        _get_cached_client=lambda *_a, **_k: (next(builds), "fast-1"), _transient_retry_count=lambda *_a: 0,
        _refresh_provider_credentials=lambda *_a, **_k: True,
        _mark_provider_unhealthy=lambda *_a, **_k: None,
        _try_configured_fallback_chain=lambda *_a, **_k: (None, None, ""),
        _try_main_fallback_chain=lambda *_a, **_k: (None, None, ""),
        _try_payment_fallback=lambda *_a, **_k: (fallback, "fb", "fallback"),
        _try_main_agent_model_fallback=lambda *_a, **_k: (fallback, "fb", "fallback"),
    ), patch("agent.auxiliary_client.load_pool", lambda _p: pool):
        if is_async:
            result = asyncio.run(async_call_llm(task="title_generation", messages=_MESSAGES, **call_kw))
        else:
            result = call_llm(task="title_generation", messages=_MESSAGES, **call_kw)
    return result.choices[0].message.content


_ERRORS = [
    pytest.param(402, {"error": {"message": "Insufficient Balance"}}, id="402-billing"),
    pytest.param(429, {"error": {"type": "server_error", "message":
                                "Upstream request failed: Rate limit exceeded."}}, id="429-upstream"),
]


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("status,body", _ERRORS)
@pytest.mark.parametrize("zen_key", ["sk-shared", "***"], ids=["matching-key", "distinct-key"])
def test_custom_zen_failure_does_not_mutate_the_main_go_pool(is_async, status, body, zen_key):
    """Zen beside Go, with a real Go pool: matching key must stay unbenched; distinct key must not move the streak."""
    pool = CredentialPool("opencode-go", [
        Key("opencode-go", "k0", "k0", "api_key", 0, "manual", "sk-shared"),
        Key("opencode-go", "k1", "k1", "api_key", 1, "manual", "sk-other"),
    ])
    sent = []

    def handle(request):
        sent.append(request.headers.get("authorization"))
        return httpx.Response(status, json=body, request=request)

    zen = _wire(handle, key=zen_key, is_async=is_async)
    runtime = {"provider": "opencode-go", "base_url": _GO, "api_key": "sk-shared"}
    with patch("agent.auxiliary_rate_limit_backoff.rate_limit_wait", return_value=0.0):
        assert _routed_call([zen] * 4, provider="custom", is_async=is_async, pool=pool,
                            main_runtime=runtime) == "fallback"
    entries = pool.entries()
    assert [entry.last_status for entry in entries] == [None, None]
    assert [entry.extra.get("failure_reason") for entry in entries] == [None, None]
    assert pool._unmatched_rotation_streak == 0
    assert sent and all(key == f"Bearer {zen_key}" for key in sent)
    assert len(sent) == (2 if status == 429 else 1)


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("client_key,benched,streak", [
    ("sk-shared", True, 0),
    ("***", False, 2),
], ids=["matching-key", "distinct-key"])
def test_custom_go_path_failure_may_still_rotate_the_main_go_pool(is_async, client_key, benched, streak):
    """Control: the same custom-route shape on Go's own origin and relay path has product affinity."""
    pool = CredentialPool("opencode-go", [
        Key("opencode-go", "k0", "k0", "api_key", 0, "manual", "sk-shared"),
        Key("opencode-go", "k1", "k1", "api_key", 1, "manual", "sk-other"),
    ])
    go = _wire(lambda request: httpx.Response(402, json={"error": {"message": "Insufficient Balance"}},
                                              request=request), key=client_key, url=_GO, is_async=is_async)
    runtime = {"provider": "opencode-go", "base_url": _GO, "api_key": "sk-shared"}
    assert _routed_call([go] * 4, provider="custom", is_async=is_async, pool=pool,
                        main_runtime=runtime) == "fallback"
    entries = pool.entries()
    assert [entry.last_status for entry in entries] == ["exhausted" if benched else None, None]
    assert pool._unmatched_rotation_streak == streak
