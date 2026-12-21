"""Regression tests for committed-attempt telemetry from custom context engines.

Plugin context engines (e.g. hermes-lcm) never write ``_last_compression_telemetry``. The commit path
already knows the transcript shape that crossed the boundary, so the committed attempt record must carry
``messages_before``/``messages_after`` from that boundary instead of only seed defaults (#173686).
"""

import json
import logging
from unittest.mock import patch

from agent.context_compressor import ContextCompressor
from agent.conversation_compression import compress_context

SECRET = "TOPSECRET_TRANSCRIPT_TEXT"


class _TodoStore:
    def format_for_injection(self):
        return ""


class _Agent:
    def __init__(self, compressor):
        self.context_compressor = compressor
        self.session_id = "session-custom-telemetry-test"
        self.platform = "cli"
        self.model = "test/main-model"
        self.provider = "test-provider"
        self.tools = []
        self._compression_feasibility_checked = True
        self.compression_in_place = False
        self._memory_manager = None
        self._session_db = None
        self._todo_store = _TodoStore()
        self._cached_system_prompt = None

    def _emit_status(self, _message):
        pass

    def _emit_warning(self, _message):
        pass

    def _invalidate_system_prompt(self):
        self._cached_system_prompt = None

    def _build_system_prompt(self, system_message):
        return system_message

    def commit_memory_session(self, _messages):
        pass


def _compressor():
    with patch("agent.context_compressor.get_model_context_length", return_value=100_000):
        compressor = ContextCompressor(
            model="test/main-model", provider="test-provider", threshold_percent=0.50, quiet_mode=True,
            config_context_length=100_000,
        )
    compressor.tail_token_budget = 10
    return compressor


def _messages():
    msgs = [{"role": "system", "content": "system prompt"}]
    for idx in range(10):
        msgs.append({"role": "user", "content": f"user message {idx} {SECRET}"})
        msgs.append({"role": "assistant", "content": f"assistant reply {idx} {SECRET}"})
    return msgs


def _attempt_records(caplog):
    prefix = "context compression attempt telemetry: "
    return [
        json.loads(record.getMessage().split(prefix, 1)[1])
        for record in caplog.records
        if prefix in record.getMessage()
    ]


def _run_custom_engine(monkeypatch, caplog, *, compress, messages=None, verbatim_tail=None):
    compressor = _compressor()
    monkeypatch.setattr(compressor, "_record_committed_compression_effect", None)
    monkeypatch.setattr(compressor, "compress", compress)
    agent = _Agent(compressor)
    with caplog.at_level(logging.INFO, logger="agent.conversation_compression"):
        result, _ = compress_context(
            agent, messages if messages is not None else _messages()[1:5], "sys",
            force=True, trigger="pre_api", verbatim_tail=verbatim_tail,
        )
    [record] = _attempt_records(caplog)
    return result, record


def test_custom_engine_commit_records_boundary_message_counts(monkeypatch, caplog):
    def compress(messages, **kwargs):
        return messages[-2:]

    result, record = _run_custom_engine(monkeypatch, caplog, compress=compress)

    assert len(result) == 2
    assert (record["commit_status"], record["trigger_source"]) == ("committed", "pre_api")
    assert (record["messages_before"], record["messages_after"]) == (4, 2)
    assert record["method"] == "none"
    assert SECRET not in json.dumps(record)
    assert not {"tokens_before", "tokens_after", "tokens_reclaimed"} & record.keys()


def test_custom_engine_commit_ignores_stale_previous_attempt_telemetry(monkeypatch, caplog):
    compressor = _compressor()

    def compress(messages, **kwargs):
        seed = compressor._compression_telemetry_seed
        compressor._last_compression_telemetry = {
            **seed, "attempt_id": "previous-attempt", "messages_before": 9, "messages_after": 7,
            "method": "custom",
        }
        return messages[-2:]

    monkeypatch.setattr(compressor, "_record_committed_compression_effect", None)
    monkeypatch.setattr(compressor, "compress", compress)
    with caplog.at_level(logging.INFO, logger="agent.conversation_compression"):
        result, _ = compress_context(_Agent(compressor), _messages()[1:5], "sys", force=True, trigger="pre_api")

    [record] = _attempt_records(caplog)
    assert len(result) == 2
    assert (record["messages_before"], record["messages_after"]) == (4, 2)
    assert record["method"] == "none"


def test_custom_engine_commit_keeps_its_own_attempt_measurements(monkeypatch, caplog):
    compressor = _compressor()

    def compress(messages, **kwargs):
        seed = compressor._compression_telemetry_seed
        compressor._last_compression_telemetry = {
            **seed, "messages_before": 9, "messages_after": 7, "method": "custom",
        }
        return messages[-2:]

    monkeypatch.setattr(compressor, "_record_committed_compression_effect", None)
    monkeypatch.setattr(compressor, "compress", compress)
    with caplog.at_level(logging.INFO, logger="agent.conversation_compression"):
        result, _ = compress_context(_Agent(compressor), _messages()[1:5], "sys", force=True, trigger="pre_api")

    [record] = _attempt_records(caplog)
    assert len(result) == 2
    assert (record["messages_before"], record["messages_after"]) == (9, 7)
    assert record["method"] == "custom"


def test_custom_engine_commit_counts_rejoined_partial_tail(monkeypatch, caplog):
    head, tail = _messages()[1:3], _messages()[3:5]
    candidate = [dict(head[0], metadata={"compacted": True}), head[1]]

    def compress(_messages, **kwargs):
        return candidate

    result, record = _run_custom_engine(
        monkeypatch, caplog, compress=compress, messages=head, verbatim_tail=tail,
    )

    assert record["commit_status"] == "committed"
    assert result == candidate
    assert (record["messages_before"], record["messages_after"]) == (4, 4)


def test_aborted_custom_engine_attempt_carries_no_message_counts(monkeypatch, caplog):
    def compress(messages, **kwargs):
        return messages

    result, record = _run_custom_engine(monkeypatch, caplog, compress=compress)

    assert record["commit_status"] == "aborted"
    assert record["failure_class"] == "no_progress"
    assert "messages_before" not in record and "messages_after" not in record
    assert len(result) == 4
