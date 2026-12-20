"""Regression coverage: the auxiliary client cache key follows the pooled credential (#113022).

Points 1/2/5 of the issue: a token rotated or refreshed by another process must yield a new
client instead of a 401 round trip on the cached one, including while a per-model cooldown
hides the entry from ``peek()``.
"""

import contextlib
import json
import socket
import time
from dataclasses import replace
from unittest.mock import patch

import httpx
import pytest

import agent.anthropic_credentials as anth_cred
import agent.auxiliary_client as aux
from agent.credential_pool import CredentialPool, PooledCredential
from hermes_cli import auth, models
from hermes_cli.auth import write_credential_pool

MODEL = "claude-sonnet-4-5"


def _seed(provider: str, token: str, *, model_cooldown: str | None = None) -> None:
    row = {
        "id": "entry-1", "label": "pooled", "auth_type": "oauth", "priority": 1, "source": "manual",
        "access_token": token, "refresh_token": f"rt-{token}", "expires_at": time.time() + 3600,
    }
    if model_cooldown:
        row["model_cooldowns"] = {model_cooldown: time.time() + 600}
    write_credential_pool(provider, [row])


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setattr(aux, "_client_cache", {})
    # HERMES_HOME only redirects Hermes-owned state; the borrowed Claude Code
    # reader still consults ~/.claude/.credentials.json and the macOS Keychain,
    # so an ambient login on the host would seed a second un-cooled-down pool
    # entry and break the cooldown assertions below (#114424).
    monkeypatch.setattr(anth_cred, "read_claude_code_credentials", lambda: None)
    return tmp_path / "hermes"




@pytest.mark.parametrize("provider", ["anthropic", "openai-codex"])
def test_pool_token_rotation_changes_cache_key_and_hides_the_secret(isolated_home, provider):
    """Same entry id, new token -> different key; the token itself never enters the key."""
    _seed(provider, "tok-old")
    before = aux._client_cache_key(provider, async_mode=False, model=MODEL)
    _seed(provider, "tok-new")
    after = aux._client_cache_key(provider, async_mode=False, model=MODEL)

    assert before != after
    flat = repr(before) + repr(after)
    assert "tok-old" not in flat and "tok-new" not in flat
    # unchanged credentials still hit the same entry (control)
    assert aux._client_cache_key(provider, async_mode=False, model=MODEL) == after


def test_pool_cache_hint_follows_rotation_during_per_model_cooldown(isolated_home):
    """A per-model cooldown hides the entry from peek(); the hint must still track the token."""
    _seed("anthropic", "tok-old", model_cooldown=MODEL)
    before = aux._pool_cache_hint("anthropic")
    _seed("anthropic", "tok-new", model_cooldown=MODEL)
    after = aux._pool_cache_hint("anthropic")

    assert before.startswith("anthropic::") and after.startswith("anthropic::")
    assert before != after
    assert "tok-" not in before + after


def _seed_two(provider: str, first_token: str, second_token: str) -> None:
    rows = []
    for idx, token in ((1, first_token), (2, second_token)):
        rows.append({
            "id": f"entry-{idx}", "label": f"pooled-{idx}", "auth_type": "oauth", "priority": idx,
            "source": "manual", "access_token": token, "refresh_token": f"rt-{token}",
            "expires_at": time.time() + 3600,
        })
    write_credential_pool(provider, rows)


def test_sibling_entry_rotation_does_not_churn_selected_entry_key(isolated_home):
    """Only the peeked entry's key is digested: rotating entry-2 keeps entry-1's client cached."""
    _seed_two("anthropic", "tok-a1", "tok-b1")
    before = aux._pool_cache_hint("anthropic")
    assert before.startswith("anthropic:entry-1:")
    _seed_two("anthropic", "tok-a1", "tok-b2")  # sibling rotated, selection unchanged
    assert aux._pool_cache_hint("anthropic") == before
    _seed_two("anthropic", "tok-a2", "tok-b2")  # the selected entry itself rotated
    after = aux._pool_cache_hint("anthropic")
    assert after.startswith("anthropic:entry-1:") and after != before
    assert "tok-" not in before + after


OR_MODEL = "openai/gpt-target"


def _completion(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/responses"):
        done = {"type": "response.completed", "sequence_number": 0, "response": {
            "id": "r", "object": "response", "created_at": 0, "model": OR_MODEL, "status": "completed",
            "output": [{"type": "message", "id": "m", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": "ok", "annotations": []}]}]}}
        return httpx.Response(200, request=request, headers={"content-type": "text/event-stream"},
                              content=f"event: response.completed\ndata: {json.dumps(done)}\n\n".encode())
    return httpx.Response(200, request=request, json={
        "id": "x", "object": "chat.completion", "created": 0, "model": OR_MODEL,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
    })


def _two_key_pool_calls(change_k0, *, provider: str):
    """Two ``_get_cached_client`` calls on a real two-key pool; returns (reused?, tokens sent).

    k0 carries a cooldown for another model (so a model-less peek selects k1 while a
    model-aware selection picks k0). ``change_k0`` mutates k0 between the calls the way an
    external token refresh or a 429 cooldown on the requested model would.
    """
    canonical = provider
    other = OR_MODEL if aux._normalize_resolved_model(OR_MODEL, canonical) != OR_MODEL else "openai/other"
    keys = [
        PooledCredential(canonical, "k0", "k0", "api_key", 0, "manual", "tok-k0",
                         model_cooldowns={other: time.time() + 600}),
        PooledCredential(canonical, "k1", "k1", "api_key", 1, "manual", "tok-k1"),
    ]
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers["authorization"].removeprefix("Bearer "))
        return _completion(request)

    transport = httpx.MockTransport(handler)
    patches = [
        patch.object(aux, "load_pool", side_effect=lambda _p: CredentialPool(canonical, [replace(k) for k in keys])),
        patch.object(aux, "_openai_http_client_kwargs", side_effect=lambda *_a, async_mode=False, **_k: {
            "http_client": httpx.Client(transport=transport)}),
        patch("socket.socket.connect", side_effect=AssertionError("network use in a cache-key test")),
        patch("socket.create_connection", side_effect=AssertionError("network use in a cache-key test")),
        patch("socket.getaddrinfo", side_effect=AssertionError("network use in a cache-key test")),
    ]
    if provider == "nous":
        patches += [
            patch.object(auth, "_nous_invoke_jwt_is_usable", return_value=True),
            patch.object(auth, "_agent_key_is_usable", return_value=True),
            patch.object(models, "get_nous_recommended_aux_model", return_value=OR_MODEL),
        ]
    if provider == "openai-codex":
        patches.append(patch.object(aux, "_codex_cloudflare_headers", return_value={}))
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        first, wire_model = aux._get_cached_client(provider, OR_MODEL)
        assert first is not None
        first.chat.completions.create(model=wire_model, messages=[{"role": "user", "content": "hi"}])
        keys[0] = change_k0(keys[0])
        second, wire_model = aux._get_cached_client(provider, OR_MODEL)
        assert second is not None
        second.chat.completions.create(model=wire_model, messages=[{"role": "user", "content": "hi"}])
    return first is second, sent


def _refresh_k0(k0: PooledCredential) -> PooledCredential:
    return replace(k0, access_token="tok-k0-new")


def _cool_k0(k0: PooledCredential) -> PooledCredential:
    wire = aux._normalize_resolved_model(OR_MODEL, k0.provider)
    return replace(k0, model_cooldowns={wire: time.time() + 600})


_ROUTES = ["openrouter", "nous", "openai-codex"]


@pytest.mark.parametrize("provider", _ROUTES)
def test_cached_pool_client_rebuilds_when_its_model_aware_key_is_refreshed(isolated_home, provider):
    reused, sent = _two_key_pool_calls(_refresh_k0, provider=provider)
    assert not reused
    assert sent == ["tok-k0", "tok-k0-new"]


@pytest.mark.parametrize("provider", _ROUTES)
def test_cached_pool_client_rebuilds_when_its_key_cools_down_for_the_model(isolated_home, provider):
    reused, sent = _two_key_pool_calls(_cool_k0, provider=provider)
    assert not reused
    assert sent == ["tok-k0", "tok-k1"]


@pytest.mark.parametrize("provider", _ROUTES)
def test_cached_pool_client_is_reused_while_its_key_is_unchanged(isolated_home, provider):
    reused, sent = _two_key_pool_calls(lambda k0: k0, provider=provider)
    assert reused
    assert sent == ["tok-k0", "tok-k0"]
