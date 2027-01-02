"""#168997 bug 4: `hermes pm update` must name the GitHub anonymous rate limit and how to lift it."""
from __future__ import annotations

from urllib.error import HTTPError

import pytest

from pm import update as pm_update


def _http_error(url: str, code: int, reason: str) -> HTTPError:
    return HTTPError(url, code, reason, {}, None)


@pytest.fixture
def no_retry(monkeypatch):
    monkeypatch.setattr(pm_update, "retry_network", lambda fn: fn())


def test_github_api_rate_limit_error_includes_gh_token_hint(monkeypatch, no_retry):
    url = "https://api.github.com/repos/NousResearch/hermes-agent/releases?per_page=30"

    def refuse(req, timeout=60):
        raise _http_error(url, 403, "rate limit exceeded")

    monkeypatch.setattr("hermes_cli.urllib_security.open_credentialed_url", refuse)
    with pytest.raises(RuntimeError) as caught:
        pm_update._get_json(url)
    assert "set GH_TOKEN (or run gh auth login) to lift GitHub's anonymous rate limit" in str(caught.value)


def test_github_429_and_text_fetch_also_get_the_hint(monkeypatch, no_retry):
    url = "https://api.github.com/repos/NousResearch/hermes-agent/releases/latest"

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"rate limited"

    def refuse(req, timeout=60):
        raise _http_error(url, 429, "Too Many Requests")

    monkeypatch.setattr("hermes_cli.urllib_security.open_credentialed_url", refuse)
    with pytest.raises(RuntimeError, match="set GH_TOKEN"):
        pm_update._get_text(url)


def test_non_github_403_is_not_rewritten(monkeypatch, no_retry):
    url = "https://example.org/index.json"

    def refuse(req, timeout=60):
        raise _http_error(url, 403, "Forbidden")

    monkeypatch.setattr("hermes_cli.urllib_security.open_credentialed_url", refuse)
    with pytest.raises(HTTPError):
        pm_update._get_json(url)
