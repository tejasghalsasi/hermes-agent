"""A benched Anthropic credential parks a cron job through its resettable window (#160810).

The wait is route-aware: the explicit base-URL route pins the token it sends, while the env
route tries the pool first and waits for the earliest credential free for the model. Only a
resettable rate-limit window yields ``retry_after`` (decided by the stored bench kind, never
by the time left); an entitlement sentinel never becomes a hold's availability date. Every
case is read back through ``cron.quota_hold.hold_seconds_from_failure``.
"""
import json
import time

import anthropic
import httpx
import pytest

ENV_TOKEN = "fixture-env-token-63h-0001"
SPARE_TOKEN = "fixture-spare-token-1h-0002"
FABLE, OPUS = "claude-fable-5-2", "claude-opus-5-5"
RATE_LIMIT_MESSAGE = "This request would exceed your account's rate limit. Please try again later."


def _plan_429(claim: str, reset: float) -> anthropic.RateLimitError:
    body = {"type": "error", "error": {"type": "rate_limit_error", "message": RATE_LIMIT_MESSAGE}}
    response = httpx.Response(
        429, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"), json=body,
        headers={
            "retry-after": str(int(reset - time.time())),
            "anthropic-ratelimit-unified-status": "rejected",
            "anthropic-ratelimit-unified-representative-claim": claim,
            "anthropic-ratelimit-unified-reset": str(int(reset)),
            "anthropic-ratelimit-unified-5h-status": "allowed",
        },
    )
    return anthropic.RateLimitError(f"Error code: 429 - {body}", response=response, body=body)


def _isolated_home(tmp_path, monkeypatch):
    root = tmp_path / "hermes-root"
    root.mkdir()
    (tmp_path / "fakehome").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "fakehome"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "fakehome"))
    for var in ("ANTHROPIC_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "HERMES_INFERENCE_PROVIDER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(root))
    import hermes_constants
    monkeypatch.setattr(hermes_constants, "_default_hermes_root_memo", None, raising=False)
    return root


def _env_token_beside_pool_row(tmp_path, monkeypatch, *, spare: bool = True):
    root = _isolated_home(tmp_path, monkeypatch)
    if spare:
        rows = [{"id": "spare", "label": "spare", "auth_type": "api_key", "priority": 0,
                 "source": "manual", "access_token": SPARE_TOKEN}]
        (root / "auth.json").write_text(json.dumps({"version": 1, "credential_pool": {"anthropic": rows}}))
    monkeypatch.setenv("ANTHROPIC_API_KEY", ENV_TOKEN)
    return root


def _bench(key: str, claim: str, hours: float, model: str = OPUS) -> None:
    from agent.agent_runtime_helpers import extract_api_error_context
    from agent.credential_pool import load_pool

    load_pool("anthropic").mark_exhausted_and_rotate(
        status_code=429, error_context=extract_api_error_context(_plan_429(claim, time.time() + hours * 3600)),
        api_key_hint=key, failure_reason="rate_limit", model=model,
    )


def _bench_entitlement(key: str, model: str = OPUS) -> None:
    from agent.credential_pool import load_pool

    load_pool("anthropic").mark_exhausted_and_rotate(
        status_code=400, api_key_hint=key, failure_reason="model_entitlement", model=model,
    )


def _set_model_deadline(root, model: str, until: float) -> None:
    path = root / "auth.json"
    data = json.loads(path.read_text())
    row = next(r for r in data["credential_pool"]["anthropic"] if model in (r.get("model_cooldowns") or {}))
    row["model_cooldowns"][model] = until
    path.write_text(json.dumps(data))


def _auth_error_for_route(route: str, model: str = OPUS):
    from hermes_cli.auth import AuthError
    from hermes_cli.runtime_provider import resolve_runtime_provider

    kwargs = {"requested": "anthropic", "target_model": model}
    if route == "pinned":
        kwargs["explicit_base_url"] = "https://api.anthropic.com"
    with pytest.raises(AuthError) as excinfo:
        resolve_runtime_provider(**kwargs)
    return excinfo.value


@pytest.mark.parametrize("claim", ["seven_day", "seven_day_opus"])
@pytest.mark.parametrize("route, expected_hours", [("pinned", 63.0), ("pool-first", 1.0)])
def test_env_token_beside_a_pool_row_holds_by_route(tmp_path, monkeypatch, claim, route, expected_hours):
    from cron.quota_hold import hold_seconds_from_failure

    _env_token_beside_pool_row(tmp_path, monkeypatch)
    _bench(ENV_TOKEN, claim, 63)
    _bench(SPARE_TOKEN, claim, 1)

    exc = _auth_error_for_route(route)
    assert exc.code == "model_rate_limited"
    assert hold_seconds_from_failure(exc) == pytest.approx(expected_hours * 3600, abs=300)


@pytest.mark.parametrize("route", ["pinned", "pool-first"])
def test_aged_entitlement_bench_gives_no_hold(tmp_path, monkeypatch, route):
    from cron.quota_hold import hold_seconds_from_failure

    root = _env_token_beside_pool_row(tmp_path, monkeypatch, spare=False)
    _bench_entitlement(ENV_TOKEN)
    _set_model_deadline(root, OPUS, time.time() + 10 * 86400)  # aged well inside the year-long sentinel

    exc = _auth_error_for_route(route)
    assert exc.code == "model_rate_limited"
    assert hold_seconds_from_failure(exc) is None


@pytest.mark.parametrize("route", ["pinned", "pool-first"])
def test_account_bench_beside_a_longer_entitlement_bench_uses_no_sentinel_date(tmp_path, monkeypatch, route):
    from agent.credential_pool import load_pool
    from cron.quota_hold import hold_seconds_from_failure

    _env_token_beside_pool_row(tmp_path, monkeypatch, spare=False)
    _bench(ENV_TOKEN, "seven_day", 2)  # resettable account-wide window
    _bench_entitlement(ENV_TOKEN)      # longer model bench: the 365-day entitlement sentinel
    assert load_pool("anthropic").token_account_reset(ENV_TOKEN) > time.time() + 3600

    exc = _auth_error_for_route(route)
    assert exc.code == "model_rate_limited"
    assert hold_seconds_from_failure(exc) is None


@pytest.mark.parametrize("route", ["pinned", "pool-first"])
def test_legacy_kindless_model_cooldown_still_holds_as_a_window(tmp_path, monkeypatch, route):
    from agent.credential_pool import load_pool
    from cron.quota_hold import hold_seconds_from_failure

    root = _env_token_beside_pool_row(tmp_path, monkeypatch, spare=False)
    load_pool("anthropic")  # seed the env row so it is persisted for the legacy write
    data = json.loads((root / "auth.json").read_text())
    row = next(r for r in data["credential_pool"]["anthropic"] if r.get("source") == "env:ANTHROPIC_API_KEY")
    row["model_cooldowns"] = {OPUS: time.time() + 63 * 3600}
    row.pop("model_cooldown_kinds", None)
    (root / "auth.json").write_text(json.dumps(data))

    exc = _auth_error_for_route(route)
    assert exc.code == "model_rate_limited"
    assert hold_seconds_from_failure(exc) == pytest.approx(63 * 3600, abs=300)


def test_pinned_route_waits_on_the_pool_oauth_login_it_would_send(tmp_path, monkeypatch):
    from cron.quota_hold import hold_seconds_from_failure

    root = _isolated_home(tmp_path, monkeypatch)
    (root / "auth.json").write_text(json.dumps({"version": 1, "credential_pool": {"anthropic": [
        {"id": "login", "label": "login", "auth_type": "oauth", "priority": 0, "source": "manual",
         "access_token": "fixture-oauth-token-0003"}]}}))
    _bench("fixture-oauth-token-0003", "seven_day", 63)

    exc = _auth_error_for_route("pinned")
    assert exc.code == "model_rate_limited"
    assert hold_seconds_from_failure(exc) == pytest.approx(63 * 3600, abs=300)
