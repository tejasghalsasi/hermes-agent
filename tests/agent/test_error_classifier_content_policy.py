"""Provider safety-filter refusals classify as content_policy_blocked, never as a retryable outage."""

import pytest

from agent.error_classifier import FailoverReason, classify_api_error


class _APIError(Exception):
    def __init__(self, message, status_code=None, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body if body is not None else {}


_BIOLOGICAL_RISK = "This content was flagged for possible biological risk. Please rephrase the request."


def _openai_policy_body(message):
    return {"error": {"message": message, "type": "invalid_request_error", "code": "content_policy_violation"}}


@pytest.mark.parametrize("status, message", [
    # Output guardrail relayed by OpenRouter / the Nous Portal as an in-band 502 marked provider_unavailable.
    (502, "Upstream error from Alibaba: Output data may contain inappropriate content."),
    (None, "Upstream error from Alibaba: Output data may contain inappropriate content."),
    # Input guardrail: DashScope's documented 400 (code data_inspection_failed).
    (400, "Error code: 400 - {'error': {'message': 'Input data may contain inappropriate content.', "
          "'type': 'data_inspection_failed', 'code': 'data_inspection_failed'}}"),
])
def test_alibaba_guardrail_is_a_content_policy_block_not_an_outage(status, message):
    """Alibaba Model Studio's guardrail refuses this content; retrying the same request repeats the
    refusal, so it must not ride the 5xx / unknown retry ladder."""
    result = classify_api_error(_APIError(message, status), provider="nous", model="qwen/qwen3.8-flash")
    assert result.reason == FailoverReason.content_policy_blocked
    assert result.retryable is False


def test_codex_responses_content_policy_violation_code_is_a_policy_block():
    """A codex_responses 400 whose body carries error.code content_policy_violation is a safety
    refusal, not a malformed request: the copy must not tell the user to start a clean session
    with /new or run hermes doctor (#174186)."""
    err = _APIError(f"Error code: 400 - {{'error': {_openai_policy_body(_BIOLOGICAL_RISK)['error']}}}",
                    status_code=400, body=_openai_policy_body(_BIOLOGICAL_RISK))
    result = classify_api_error(err, provider="custom", model="mock-model")
    assert result.reason == FailoverReason.content_policy_blocked
    assert result.retryable is False
    assert result.should_fallback is True
    assert result.should_compress is False


def test_content_policy_violation_code_wins_over_generic_wording():
    """The structured code is the signal even when the refusal wording matches no pattern."""
    body = _openai_policy_body("Your request was rejected.")
    err = _APIError("Error code: 400 - {'error': {'code': 'content_policy_violation'}}",
                    status_code=400, body=body)
    result = classify_api_error(err, provider="openai-codex", model="gpt-5.5")
    assert result.reason == FailoverReason.content_policy_blocked
    assert result.retryable is False
    assert result.should_fallback is True


def test_biological_risk_wording_without_structured_code_is_a_policy_block():
    """Relays sometimes drop the structured code; the OpenAI Responses wording still identifies
    the refusal."""
    err = _APIError(f"Error code: 400 - {_BIOLOGICAL_RISK}", status_code=400)
    result = classify_api_error(err, provider="custom", model="mock-model")
    assert result.reason == FailoverReason.content_policy_blocked
    assert result.retryable is False
