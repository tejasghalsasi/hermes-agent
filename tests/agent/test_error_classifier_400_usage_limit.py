"""HTTP 400 carrying an upstream usage-limit body is a rate limit, not a format error (#181661)."""

from types import SimpleNamespace

from agent.error_classifier import FailoverReason, classify_api_error


class MockAPIError(Exception):
    """Simulates an OpenAI SDK APIStatusError."""

    def __init__(self, message, status_code=None, body=None, headers=None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body or {}
        self.response = SimpleNamespace(headers=headers or {})


_SUBSCRIPTION_LIMIT_MESSAGE = (
    "chatgpt/balanced: model \u2014 streaming upstream error: invalid_request_error: "
    "The ChatGPT user has reached their Subscription Sharing usage limit. "
    "Ask the user to try again after their usage limit resets or use an API key instead. "
    "(HTTP 400)"
)


def _subscription_limit_body():
    return {
        "error": {
            "message": _SUBSCRIPTION_LIMIT_MESSAGE,
            "type": "invalid_request_error",
            "code": "bad_request",
        }
    }


def _subscription_limit_error():
    body = _subscription_limit_body()
    return MockAPIError(f"Error code: 400 - {body}", status_code=400, body=body)


def test_400_subscription_usage_limit_body_is_rate_limit():
    result = classify_api_error(
        _subscription_limit_error(),
        provider="custom",
        model="balanced",
        base_url="http://127.0.0.1:20128/v1",
    )
    assert result.reason == FailoverReason.rate_limit
    assert result.retryable is True
    assert result.should_rotate_credential is True
    assert result.should_fallback is True


def test_400_subscription_usage_limit_body_is_rate_limit_for_omniroute():
    result = classify_api_error(_subscription_limit_error(), provider="omniroute", model="balanced")
    assert result.reason == FailoverReason.rate_limit
    assert result.retryable is True
    assert result.should_fallback is True


def test_400_usage_limit_with_structured_reset_is_rate_limit():
    body = _subscription_limit_body()
    body["error"]["resets_in_seconds"] = 3600
    err = MockAPIError(f"Error code: 400 - {body}", status_code=400, body=body)
    result = classify_api_error(err, provider="custom", model="balanced")
    assert result.reason == FailoverReason.rate_limit
    assert result.retryable is True


def test_400_unknown_parameter_stays_format_error():
    err = MockAPIError(
        "Error code: 400 - invalid_request_error: unknown parameter: foo_bar",
        status_code=400,
        body={"error": {"message": "invalid_request_error: unknown parameter: foo_bar",
                        "type": "invalid_request_error", "code": "unknown_parameter"}},
    )
    result = classify_api_error(err, provider="custom", model="balanced")
    assert result.reason == FailoverReason.format_error
    assert result.retryable is False
