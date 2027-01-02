"""#168933: a failed Nous Portal probe must be memoized briefly so every tool gate doesn't pay 8s."""
from __future__ import annotations

import pytest

from hermes_cli import nous_account as na


@pytest.fixture(autouse=True)
def _reset():
    na.reset_nous_portal_account_info_cache()
    yield
    na.reset_nous_portal_account_info_cache()


def _login(monkeypatch, token="expired-access-token"):
    state = {"access_token": token, "refresh_token": "refresh-token", "client_id": "cid"}
    monkeypatch.setattr("hermes_cli.auth.get_provider_auth_state", lambda provider: state)
    return state


def test_failed_error_payload_probe_is_memoized_until_ttl(monkeypatch):
    _login(monkeypatch)
    calls = []
    monkeypatch.setattr("hermes_cli.auth.resolve_nous_access_token", lambda: "expired-access-token")
    def fail(*a, **k):
        calls.append(1)
        raise TimeoutError("portal unreachable")
    monkeypatch.setattr(na, "_fetch_nous_account_info", fail)

    first = na.get_nous_portal_account_info()
    second = na.get_nous_portal_account_info()

    assert first.source == "error" and second.source == "error"
    assert len(calls) == 1, "a failed portal probe was retried by the next gate"
    assert second.error == first.error


def test_exception_path_is_memoized_and_force_fresh_bypasses(monkeypatch):
    _login(monkeypatch)
    calls = []
    def refresh_fail():
        calls.append(1)
        raise RuntimeError("refresh endpoint down")
    monkeypatch.setattr("hermes_cli.auth.resolve_nous_access_token", refresh_fail)

    assert na.get_nous_portal_account_info().source == "error"
    assert na.get_nous_portal_account_info().source == "error"
    assert len(calls) == 1

    assert na.get_nous_portal_account_info(force_fresh=True).source == "error"
    assert len(calls) == 2, "force_fresh must bypass the negative memo"


def test_different_account_does_not_inherit_failure(monkeypatch):
    _login(monkeypatch, token="account-a")
    calls = []
    def fail(*a, **k):
        calls.append(a[0] if a else None)
        raise TimeoutError("portal unreachable")
    monkeypatch.setattr("hermes_cli.auth.resolve_nous_access_token", lambda: "account-a")
    monkeypatch.setattr(na, "_fetch_nous_account_info", fail)
    assert na.get_nous_portal_account_info().source == "error"

    _login(monkeypatch, token="account-b")
    monkeypatch.setattr("hermes_cli.auth.resolve_nous_access_token", lambda: "account-b")
    assert na.get_nous_portal_account_info().source == "error"
    assert len(calls) == 2, "another account must not reuse the first account's failed probe"
