"""Regression tests for issue #173962: Anthropic thinking blocks are bound to the tools list.

Anthropic signs a thinking block against the request prefix, which includes the ``tools`` list.
When a session's tools change (MCP server connects/drops, skill/toolset switch, retry rebuild), the
old signed blocks no longer verify and the API answers HTTP 400 "The block is bound to a different
conversation ... The tools list differs from the one this block was created with." These tests pin:

* each signed thinking block records the tools fingerprint it was minted under, and the replay
  conversion leaves it out when the current tools list differs (same list keeps it),
* that 400 classifies as a non-retryable block-binding rejection (the one-shot strip still heals
  it once on the same provider; a repeat falls back instead of burning the retry budget),
* nothing internal ever reaches the wire and the canonical history stays untouched.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from agent.anthropic_adapter import build_anthropic_kwargs
from agent.anthropic_message_convert import (
    convert_tools_to_anthropic, stamp_thinking_tools_fingerprint, tools_binding_fingerprint,
)
from agent.chat_completion_helpers import _build_anthropic_kwargs
from agent.error_classifier import FailoverReason, classify_api_error
from agent.reasoning_params import ReasoningParamsMixin
from agent.transports.anthropic import AnthropicTransport
from agent.turn_recovery import _recover_format_errors
from agent.turn_retry_state import TurnRetryState

ANTHROPIC_URL = "https://api.anthropic.com"
MODEL = "claude-opus-4-6"
_BINDING_ERROR = (
    "messages.1.content.0: Invalid `signature` in `thinking` block. The block is bound to a "
    "different conversation. Remove the block, or set thinking.block_binding.prefix_mismatch_behavior "
    'to "drop_block". That setting requires the thinking-binding-controls-2026-08-01 value in the '
    "`anthropic-beta` header. The tools list differs from the one this block was created with."
)
_GENERIC_SIGNATURE_ERROR = "messages.1.content.0: Invalid `signature` in `thinking` block"


def _tool(name: str, description: str = "", properties: dict | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description or f"the {name} tool",
            "parameters": {"type": "object", "properties": properties or {"path": {"type": "string"}}},
        },
    }


TOOLS_A = [_tool("read_file", "read a file"), _tool("search_files", "search files")]
TOOLS_B = [*TOOLS_A, _tool("mcp__linear__list_issues", "list issues")]
TOOLS_REORDERED = [TOOLS_A[1], TOOLS_A[0]]
TOOLS_SCHEMA_CHANGED = [TOOLS_A[0], _tool("search_files", "search files", {"query": {"type": "string"}})]
TOOLS_DESCRIPTION_CHANGED = [TOOLS_A[0], _tool("search_files", "search files differently")]


def _fingerprint_for(tools: list[dict]) -> str:
    return tools_binding_fingerprint(convert_tools_to_anthropic(tools))


def _signed_row(tools: list[dict], *, sig: str = "sig_1", ordered: bool = True) -> dict:
    """Assistant row as the producer stores it: signed block in reasoning_details (and ordered carrier)."""
    thinking = {"type": "thinking", "thinking": "reasoning chain", "signature": sig}
    row = {
        "role": "assistant",
        "content": "answer",
        "reasoning": "reasoning chain",
        "reasoning_content": "reasoning chain",
        "reasoning_details": [dict(thinking)],
    }
    if ordered:
        row["anthropic_content_blocks"] = [
            dict(thinking), {"type": "text", "text": "answer"},
        ]
    assert stamp_thinking_tools_fingerprint(row, _fingerprint_for(tools)) > 0
    return row


def _history(tools: list[dict]) -> list[dict]:
    return [
        {"role": "user", "content": "question"},
        _signed_row(tools),
        {"role": "user", "content": "follow up"},
    ]


def _wire_assistant(kwargs: dict) -> dict:
    return next(m for m in kwargs["messages"] if m["role"] == "assistant")


def _thinking_blocks(kwargs: dict) -> list[dict]:
    return [b for b in _wire_assistant(kwargs)["content"] if b.get("type") in {"thinking", "redacted_thinking"}]


def _wire_kwargs(history: list[dict], tools: list[dict] | None) -> dict:
    return build_anthropic_kwargs(
        model=MODEL, messages=history, tools=tools, max_tokens=None,
        reasoning_config={"enabled": True, "effort": "high"}, base_url=ANTHROPIC_URL,
    )


# --- Proactive drop on tools change -------------------------------------------------------------


def test_unchanged_tools_replay_the_signed_thinking_and_leak_no_metadata():
    history = _history(TOOLS_A)
    kwargs = _wire_kwargs(history, TOOLS_A)

    thinking = _thinking_blocks(kwargs)
    assert [b.get("signature") for b in thinking] == ["sig_1"]
    assert [b.get("type") for b in _wire_assistant(kwargs)["content"]] == ["thinking", "text"]
    assert "_anthropic_tools_binding_fp" not in repr(kwargs["messages"])


@pytest.mark.parametrize(
    "tools",
    [TOOLS_B, TOOLS_REORDERED, TOOLS_SCHEMA_CHANGED, TOOLS_DESCRIPTION_CHANGED, None],
    ids=["mcp-added", "reordered", "schema-changed", "description-changed", "tools-removed"],
)
def test_changed_tools_leave_out_the_signed_thinking_before_sending(tools):
    history = _history(TOOLS_A)
    before = copy.deepcopy(history)

    kwargs = _wire_kwargs(history, tools)

    assert _thinking_blocks(kwargs) == []
    # The rest of the turn still replays; the drop is request-local and canonical history is intact.
    assert _wire_assistant(kwargs)["content"] == [{"type": "text", "text": "answer"}]
    assert history == before
    assert history[1]["reasoning_details"][0]["signature"] == "sig_1"


def test_tools_added_after_a_toolless_turn_also_drops_its_thinking():
    history = _history([])
    kwargs = _wire_kwargs(history, TOOLS_A)
    assert _thinking_blocks(kwargs) == []


def test_changed_tools_in_a_tool_loop_drops_only_thinking_and_keeps_the_tool_pair():
    row = {
        "role": "assistant",
        "content": "",
        "reasoning": "reasoning chain",
        "reasoning_content": "reasoning chain",
        "reasoning_details": [{"type": "thinking", "thinking": "reasoning chain", "signature": "sig_tool"}],
        "anthropic_content_blocks": [
            {"type": "thinking", "thinking": "reasoning chain", "signature": "sig_tool"},
            {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "a"}},
        ],
        "tool_calls": [
            {"id": "toolu_1", "type": "function",
             "function": {"name": "read_file", "arguments": '{"path": "a"}'}},
        ],
    }
    stamp_thinking_tools_fingerprint(row, _fingerprint_for(TOOLS_A))
    history = [
        {"role": "user", "content": "Q"}, row,
        {"role": "tool", "tool_call_id": "toolu_1", "content": "file body"},
        {"role": "user", "content": "next"},
    ]

    same = _wire_kwargs(history, TOOLS_A)
    assert [b["type"] for b in _wire_assistant(same)["content"]] == ["thinking", "tool_use"]
    assert [b.get("signature") for b in _thinking_blocks(same)] == ["sig_tool"]

    changed = _wire_kwargs(history, TOOLS_B)
    assert [b["type"] for b in _wire_assistant(changed)["content"]] == ["tool_use"]
    assert any(
        b.get("type") == "tool_result" and b.get("tool_use_id") == "toolu_1"
        for m in changed["messages"] if m["role"] == "user"
        for b in (m["content"] if isinstance(m["content"], list) else [])
    )


def test_tools_fingerprint_ignores_transport_only_markers_but_tracks_order_and_schema():
    base = convert_tools_to_anthropic(TOOLS_A)
    marked = copy.deepcopy(base)
    marked[-1]["cache_control"] = {"type": "ephemeral"}
    marked[0]["eager_input_streaming"] = False
    assert tools_binding_fingerprint(base) == tools_binding_fingerprint(marked)
    assert tools_binding_fingerprint(base) != tools_binding_fingerprint(
        convert_tools_to_anthropic(TOOLS_REORDERED)
    )
    assert tools_binding_fingerprint(base) != tools_binding_fingerprint(
        convert_tools_to_anthropic(TOOLS_SCHEMA_CHANGED)
    )


def test_redacted_thinking_is_bound_to_the_tools_list_too():
    row = {
        "role": "assistant",
        "content": "answer",
        "reasoning_details": [{"type": "redacted_thinking", "data": "opaque-blob"}],
    }
    stamp_thinking_tools_fingerprint(row, _fingerprint_for(TOOLS_A))
    history = [{"role": "user", "content": "Q"}, row, {"role": "user", "content": "more"}]

    assert [b.get("data") for b in _thinking_blocks(_wire_kwargs(history, TOOLS_A))] == ["opaque-blob"]
    assert _thinking_blocks(_wire_kwargs(history, TOOLS_B)) == []


def test_legacy_unstamped_thinking_still_replays_under_any_tools_list():
    history = _history(TOOLS_A)
    for key in ("reasoning_details", "anthropic_content_blocks"):
        for block in history[1][key]:
            block.pop("_anthropic_tools_binding_fp", None)

    kwargs = _wire_kwargs(history, TOOLS_B)

    assert [b.get("signature") for b in _thinking_blocks(kwargs)] == ["sig_1"]


def test_signed_route_only_kimi_replays_its_own_blocks_regardless_of_tools():
    """Kimi's contract is unsigned reasoning echo, not Anthropic signature binding: no stripping."""
    history = _history(TOOLS_A)
    row = history[1]
    # Restamp under a clearly different fingerprint and use Kimi's route.
    stamp_thinking_tools_fingerprint(row, "fingerprint-from-another-tools-list")
    from agent.anthropic_message_convert import convert_messages_to_anthropic

    _, wire = convert_messages_to_anthropic(
        history, base_url="https://api.kimi.com/coding", model="kimi-k2.5",
        tools_fingerprint=_fingerprint_for(TOOLS_B),
    )
    blocks = [b for m in wire if m["role"] == "assistant" for b in m["content"]]
    assert [b.get("signature") for b in blocks if b.get("type") == "thinking"] == ["sig_1"]
    assert "_anthropic_tools_binding_fp" not in repr(wire)


# --- Production capture stamps the request's fingerprint ---------------------------------------


class _AnthropicAgent:
    api_mode = "anthropic_messages"
    provider = "anthropic"
    model = MODEL
    max_tokens = 8192
    _is_anthropic_oauth = False
    _anthropic_base_url = ANTHROPIC_URL
    _anthropic_preserve_dots = staticmethod(lambda: False)
    _ephemeral_max_output_tokens = None
    context_compressor = None
    _hold_stream = False
    _last_response_reasoning_tokens = 0
    verbose_logging = False
    reasoning_callback = None
    stream_delta_callback = None
    _stream_callback = None

    def _get_transport(self):
        return AnthropicTransport()

    def _prepare_anthropic_messages_for_api(self, messages):
        return messages

    def _extract_reasoning(self, message):
        return getattr(message, "reasoning", None)

    def _strip_think_blocks(self, text):
        return text

    def _needs_thinking_reasoning_pad(self):
        return False


def _produce_assistant_row(agent: _AnthropicAgent, tools: list[dict]) -> dict:
    """Drive the request build + response capture production path for one turn."""
    _build_anthropic_kwargs(agent, [{"role": "user", "content": "Q"}], tools,
                            {"enabled": True, "effort": "high"}, {})
    response = SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking="chain of thought", signature="sig_live"),
            SimpleNamespace(type="text", text="reply"),
        ],
        stop_reason="end_turn",
        stop_details=None,
    )
    normalized = AnthropicTransport().normalize_response(response)
    return ReasoningParamsMixin._build_assistant_message(agent, normalized, "end_turn")


def test_capture_stamps_the_tools_fingerprint_and_next_request_honors_it():
    agent = _AnthropicAgent()
    row = _produce_assistant_row(agent, TOOLS_A)

    stamped = [b["_anthropic_tools_binding_fp"] for b in row["reasoning_details"]]
    assert stamped == [_fingerprint_for(TOOLS_A)]

    history = [{"role": "user", "content": "Q"}, row, {"role": "user", "content": "next"}]
    same = _wire_kwargs(history, TOOLS_A)
    changed = _wire_kwargs(history, TOOLS_B)

    assert [b.get("signature") for b in _thinking_blocks(same)] == ["sig_live"]
    assert _thinking_blocks(changed) == []
    # Canonical history retains the block + stamp for a later switch back to the original toolset.
    assert row["reasoning_details"][0]["signature"] == "sig_live"
    assert row["reasoning_details"][0]["_anthropic_tools_binding_fp"] == _fingerprint_for(TOOLS_A)


# --- The 400 classification + recovery ---------------------------------------------------------


class _FakeApiError(Exception):
    def __init__(self, message: str):
        body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
        super().__init__(f"Error code: 400 - {body}")
        self.status_code = 400
        self.body = body


def test_block_binding_400_is_non_retryable_and_marks_the_binding_recovery():
    result = classify_api_error(_FakeApiError(_BINDING_ERROR), provider="anthropic", model=MODEL)

    assert result.reason == FailoverReason.thinking_signature
    assert result.retryable is False
    assert result.should_fallback is True
    assert result.error_context.get("thinking_block_binding") is True


def test_generic_thinking_signature_400_keeps_its_retryable_verdict():
    result = classify_api_error(_FakeApiError(_GENERIC_SIGNATURE_ERROR), provider="anthropic", model=MODEL)

    assert result.reason == FailoverReason.thinking_signature
    assert result.retryable is True
    assert result.should_fallback is False
    assert "thinking_block_binding" not in (result.error_context or {})


def test_binding_wording_with_other_prefix_triggers_still_classifies_as_binding():
    """#163155 / #139791 hit the same block-binding rejection from effort pins or compaction."""
    message = (
        "messages.2.content.0: Invalid `signature` in `thinking` block. The block is bound to a "
        "different conversation. Remove the block, or set thinking.block_binding.prefix_mismatch_behavior "
        'to "drop_block". The reasoning effort differs from the one this block was created with.'
    )
    result = classify_api_error(_FakeApiError(message), provider="anthropic", model=MODEL)
    assert result.reason == FailoverReason.thinking_signature
    assert result.retryable is False and result.should_fallback is True
    assert result.error_context.get("thinking_block_binding") is True


def _recovery_agent() -> SimpleNamespace:
    agent = SimpleNamespace(
        api_mode="anthropic_messages", provider="anthropic", model=MODEL, base_url=ANTHROPIC_URL,
        session_id="s1", _session_db=None, persistence=None, _persist_disabled=True,
        context_compressor=None, log_prefix="", _vprint=lambda *a, **k: None,
    )
    return agent


def test_binding_rejection_drops_stale_thinking_once_on_the_same_provider():
    agent = _recovery_agent()
    history = [
        {"role": "user", "content": "Q"},
        _signed_row(TOOLS_A, ordered=False),
        {"role": "user", "content": "next"},
    ]
    history[1].pop("anthropic_content_blocks", None)
    api_messages = copy.deepcopy(history)
    retry = TurnRetryState()
    binding = SimpleNamespace(
        reason=FailoverReason.thinking_signature, retryable=False, should_fallback=True,
        error_context={"thinking_block_binding": True},
    )

    assert _recover_format_errors(agent, _FakeApiError(_BINDING_ERROR), binding, retry,
                                  history, api_messages) is True
    assert retry.thinking_sig_retry_attempted
    # The request copy lost its signed thinking + readable mirror; canonical history is untouched.
    assert "reasoning_details" not in api_messages[1]
    assert "reasoning_content" not in api_messages[1]
    assert history[1]["reasoning_details"][0]["signature"] == "sig_1"

    # A second identical rejection does not spend another retry on the same request.
    second_api_messages = copy.deepcopy(history)
    assert _recover_format_errors(agent, _FakeApiError(_BINDING_ERROR), binding, retry,
                                  history, second_api_messages) is False


def test_binding_rejection_with_no_stored_thinking_does_not_retry_the_same_request():
    agent = _recovery_agent()
    history = [{"role": "user", "content": "Q"}, {"role": "assistant", "content": "answer"}]
    retry = TurnRetryState()
    binding = SimpleNamespace(
        reason=FailoverReason.thinking_signature, retryable=False, should_fallback=True,
        error_context={"thinking_block_binding": True},
    )

    assert _recover_format_errors(agent, _FakeApiError(_BINDING_ERROR), binding, retry,
                                  history, copy.deepcopy(history)) is False


def test_spent_block_binding_verdict_takes_fallback_instead_of_the_retry_budget():
    """A retryable=False binding verdict must not be caught by RETRYABLE_CLIENT_REASONS."""
    from unittest.mock import patch

    from agent.turn_api_error import settle_unrecovered_error

    class _Agent:
        log_prefix = ""
        verbose = False
        provider = "anthropic"
        model = MODEL
        base_url = ANTHROPIC_URL
        _fallback_chain = [object()]
        _fallback_index = 0
        _credential_pool = None

        def __init__(self):
            self.activated = []

        def _has_pending_fallback(self):
            return True

        def _try_activate_fallback(self, **kwargs):
            self.activated.append(kwargs.get("reason"))
            return True

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    agent = _Agent()
    err = _FakeApiError(_BINDING_ERROR)
    classified = classify_api_error(err, provider="anthropic", model=MODEL)
    retry = SimpleNamespace(
        image_shrink_retry_attempted=False, reasoning_mandatory_retry_visit=None,
        provider_stale_refresh_attempted=True, primary_recovery_attempted=False,
        restart_with_redirected_messages=False, thinking_sig_retry_attempted=True,
    )
    with patch("agent.conversation_loop._credential_refresh_profile", lambda a: None), patch(
        "agent.conversation_loop._arm_fallback_restart", lambda agent, msgs, prompt, retry: prompt
    ):
        verdict = settle_unrecovered_error(
            agent, api_error=err, classified=classified, _retry=retry, status_code=400,
            error_msg=str(err), is_context_length_error=False, is_rate_limited=False,
            _is_zai_coding_overload=False, _provider="anthropic", _base=ANTHROPIC_URL,
            _model=MODEL, messages=[], api_messages=[], api_kwargs={}, active_system_prompt="",
            conversation_history=None, approx_tokens=10, retry_count=0, max_retries=3,
            compression_attempts=0, api_call_count=1,
        )
    assert verdict.action == "break"
    assert agent.activated == [FailoverReason.thinking_signature]
