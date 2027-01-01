"""#181712: a local server-type verdict is cached per credential, not per URL alone.

The probe sends the caller's api_key, so a verdict obtained with one key (a 401
negative, or a positive backend type) must not answer a lookup made with another
key at the same URL, in process or through the disk memo.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import agent.model_metadata as mm


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    mm._endpoint_probe_path_cache.clear()
    yield
    mm._endpoint_probe_path_cache.clear()


def _responder(routes):
    """An httpx.Client stand-in: *routes* maps a URL suffix to a MagicMock response."""
    client = MagicMock()
    client.__enter__ = lambda s: client
    client.__exit__ = MagicMock(return_value=False)

    def _get(url, *a, **k):
        for suffix, resp in routes.items():
            if url.endswith(suffix):
                return resp
        miss = MagicMock(status_code=404, text="")
        miss.json.side_effect = ValueError("not json")
        return miss

    client.get.side_effect = _get
    return client


def _ok(payload):
    resp = MagicMock(status_code=200, text="")
    resp.json.return_value = payload
    return resp


def _lmstudio_client():
    return _responder({"/api/v1/models": _ok({"data": []})})


def _llamacpp_client():
    return _responder({"/v1/props": MagicMock(status_code=200, text='{"default_generation_settings": {}}')})


def _denied_client():
    return _responder({})


def test_negative_verdict_does_not_answer_a_corrected_key():
    """A 401 from the old key must not pin None for the corrected key at the same URL."""
    url = "http://127.0.0.1:19081/v1"
    with patch("httpx.Client", return_value=_denied_client()):
        assert mm.detect_local_server_type(url, api_key="old-key") is None
    corrected = _lmstudio_client()
    with patch("httpx.Client", return_value=corrected):
        assert mm.detect_local_server_type(url, api_key="new-key") == "lm-studio"
    assert corrected.get.called


def test_positive_verdict_is_not_shared_across_keys_in_process():
    """Two keys on one URL can reach two backends; the in-process memo is per key."""
    url = "http://127.0.0.1:19082/v1"
    with patch("httpx.Client", return_value=_lmstudio_client()):
        assert mm.detect_local_server_type(url, api_key="lm-key") == "lm-studio"
    other = _llamacpp_client()
    with patch("httpx.Client", return_value=other):
        assert mm.detect_local_server_type(url, api_key="llama-key") == "llamacpp"
    assert other.get.called


def test_disk_verdict_is_scoped_to_the_credential():
    """A fresh process with another key must re-probe instead of reading the first key's row."""
    url = "http://127.0.0.1:19083/v1"
    with patch("httpx.Client", return_value=_lmstudio_client()):
        assert mm.detect_local_server_type(url, api_key="lm-key") == "lm-studio"
    mm._endpoint_probe_path_cache.clear()  # simulate a fresh process
    other = _llamacpp_client()
    with patch("httpx.Client", return_value=other):
        assert mm.detect_local_server_type(url, api_key="llama-key") == "llamacpp"
    assert other.get.called


def test_keyed_disk_verdict_does_not_answer_a_keyless_lookup():
    """The keyless slot keeps the bare URL and must never see a keyed verdict."""
    url = "http://127.0.0.1:19084/v1"
    with patch("httpx.Client", return_value=_lmstudio_client()):
        assert mm.detect_local_server_type(url, api_key="lm-key") == "lm-studio"
    mm._endpoint_probe_path_cache.clear()
    keyless = _denied_client()
    with patch("httpx.Client", return_value=keyless):
        assert mm.detect_local_server_type(url) is None
    assert keyless.get.called
