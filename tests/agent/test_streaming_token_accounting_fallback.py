"""Regression tests for #12023: streaming responses whose provider omits usage must not
silently leave token/cost/context accounting at 0/0.

A provider that ignores ``stream_options: {"include_usage": true}`` (MiniMax via
OpenRouter, others) assembles a response with ``usage=None``. The accounting path
must fall back to rough token estimates, warn, accumulate session counters, update
the context compressor and persist the estimated delta.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agent.model_metadata import estimate_messages_tokens_rough, estimate_tokens_rough
from agent.usage_pricing import CostResult


def _agent(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from run_agent import AIAgent
    return AIAgent(api_key="k", base_url="https://inference-api.nousresearch.com/v1", provider="nous",
                   api_mode="chat_completions", model="anthropic/claude-fable-5.1", session_id="t",
                   platform="cli", quiet_mode=True, skip_context_files=True, skip_memory=True,
                   save_trajectories=False, enabled_toolsets=["file"])


def test_usage_less_response_estimates_tokens_and_persists(tmp_path, monkeypatch, caplog):
    from agent import turn_usage

    monkeypatch.setattr(turn_usage, "estimate_usage_cost", lambda *a, **k: CostResult(
        amount_usd=Decimal("0.0123"), status="estimated", source="official_docs_snapshot", label="~$0.01"))
    agent = _agent(tmp_path, monkeypatch)
    try:
        compressor = agent.context_compressor
        compressor.last_prompt_tokens = compressor.last_completion_tokens = compressor.last_total_tokens = 0
        compressor.last_real_prompt_tokens = 0
        compressor._provider_omits_usage = False
        agent._usage_anchor = None
        agent._session_db, agent._session_db_created = MagicMock(), True

        content = "A detailed answer about token accounting. " * 12
        messages = [{"role": "user", "content": "Explain why token accounting matters, at length."}]
        response = SimpleNamespace(
            usage=None, id="stream-test", model=agent.model,
            choices=[SimpleNamespace(
                index=0, finish_reason="stop",
                message=SimpleNamespace(role="assistant", content=content, tool_calls=None,
                                        reasoning_content=None),
            )],
        )
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="agent.turn_usage"):
            turn_usage.record_response_usage(
                agent, response, messages=messages, api_call_count=1, api_duration=0.2,
                compression_attempts=0, max_compression_attempts=3,
            )

        expected_in = estimate_messages_tokens_rough(messages)
        expected_out = estimate_tokens_rough(content)
        assert (agent.session_api_calls, agent.session_input_tokens, agent.session_output_tokens) == (
            1, expected_in, expected_out,
        )
        assert (agent.session_prompt_tokens, agent.session_completion_tokens, agent.session_total_tokens) == (
            expected_in, expected_out, expected_in + expected_out,
        )
        assert (compressor.last_prompt_tokens, compressor.last_completion_tokens,
                compressor.last_total_tokens) == (expected_in, expected_out, expected_in + expected_out)
        # Estimates are not provider truth: the route stays marked usage-less, no anchor is
        # fabricated, and the compressor does not promote the estimate to last_real_prompt_tokens.
        assert compressor.last_real_prompt_tokens == 0
        assert compressor._provider_omits_usage is True
        assert agent._usage_anchor is None
        assert agent._last_turn_usage["prompt_tokens"] == expected_in
        assert any(record.levelno == logging.WARNING and "estimated" in record.getMessage()
                   for record in caplog.records)

        (sid,), kwargs = agent._session_db.queue_token_counts.call_args
        assert sid == "t"
        assert (kwargs["input_tokens"], kwargs["output_tokens"], kwargs["api_call_count"]) == (
            expected_in, expected_out, 1,
        )
        assert kwargs["model"] == agent.model and kwargs["billing_provider"] == "nous"
        assert (kwargs["cost_status"], kwargs["estimated_cost_usd"]) == ("estimated", pytest.approx(0.0123))
        assert agent.session_estimated_cost_usd == pytest.approx(0.0123)
        assert (agent.session_cost_status, agent.session_cost_source) == ("estimated", "official_docs_snapshot")
    finally:
        agent._session_db = None
        agent.close()


def test_usage_less_tool_call_output_is_estimated(tmp_path, monkeypatch):
    from agent import turn_usage

    monkeypatch.setattr(turn_usage, "estimate_usage_cost", lambda *a, **k: CostResult(
        amount_usd=None, status="unknown", source="none", label="n/a"))
    agent = _agent(tmp_path, monkeypatch)
    try:
        agent._session_db, agent._session_db_created = None, False
        tool_calls = [SimpleNamespace(
            id="call_1", type="function",
            function=SimpleNamespace(name="terminal", arguments='{"command": "echo hello"}'),
        )]
        response = SimpleNamespace(
            usage=None,
            choices=[SimpleNamespace(
                index=0, finish_reason="tool_calls",
                message=SimpleNamespace(role="assistant", content=None, tool_calls=tool_calls,
                                        reasoning_content=None),
            )],
        )
        turn_usage.record_response_usage(
            agent, response, messages=[{"role": "user", "content": "run echo"}], api_call_count=1,
            api_duration=0.1, compression_attempts=0, max_compression_attempts=3,
        )
        assert agent.session_input_tokens > 0
        # Tool-call arguments are billed output tokens even when content is None.
        assert agent.session_output_tokens > 0
        assert agent.session_total_tokens == agent.session_input_tokens + agent.session_output_tokens
    finally:
        agent.close()


def test_usage_less_streaming_end_to_end_records_nonzero_tokens(fake_llm, caplog):
    from run_agent import AIAgent
    from tests.fakes.fake_llm_provider import Text

    answer = "hello there from a provider that ignores include_usage"
    fake_llm.push(Text(text=answer, chunk_chars=16, omit_usage=True))
    agent = AIAgent(base_url=fake_llm.base_url, api_key="sk-fake-test", provider="custom",
                    model="fake-model", quiet_mode=True, skip_context_files=True, skip_memory=True,
                    enabled_toolsets=["todo"])
    agent.stream_delta_callback = lambda _text: None
    try:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="agent.turn_usage"):
            result = agent.run_conversation("hi")
        assert result["completed"] and result["final_response"] == answer
        assert result["input_tokens"] == agent.session_input_tokens > 0
        assert result["output_tokens"] == agent.session_output_tokens > 0
        assert agent.session_prompt_tokens == agent.session_input_tokens
        assert agent.session_total_tokens == agent.session_input_tokens + agent.session_output_tokens
        assert agent.context_compressor.last_prompt_tokens > 0
        assert any(record.levelno == logging.WARNING and "estimated" in record.getMessage()
                   for record in caplog.records)
    finally:
        agent.close()
