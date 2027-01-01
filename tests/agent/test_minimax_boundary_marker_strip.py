"""MiniMax's stream-boundary marker must not reach live deltas, finished/stored text, or replay."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent.chat_completion_helpers_anthropic import completed_or_drop_stub
from agent.dsml_markup import StreamingDsmlScrubber
from agent.agent_runtime_helpers import strip_think_blocks
from agent.stream_delivery import StreamDeliveryMixin
from agent.think_scrubber import StreamingThinkScrubber
from agent.transports.anthropic import AnthropicTransport
from tests.agent.test_anthropic_message_stop import _agent, _event, _stream_cm, _text_delta

try:
    from agent.minimax_markup import StreamingMinimaxScrubber, strip_minimax_markers
except ImportError:  # baseline before the marker module exists: fail the behavior assertions, not collection
    StreamingMinimaxScrubber = strip_minimax_markers = None

MARKER = "\x1b[e~["
BARE_MARKER = "[e~["
CLEAN = "The release has three parts."


class _Stream(StreamDeliveryMixin):
    session_id = model = provider = platform = ""
    _stream_callback = reasoning_callback = None

    def __init__(self):
        self.shown = []
        self.stream_delta_callback = self.shown.append
        self._stream_think_scrubber = StreamingThinkScrubber()
        self._stream_dsml_scrubber = StreamingDsmlScrubber()

    def _strip_think_blocks(self, text):
        return strip_think_blocks(self, text)


def _stream(text, size):
    agent = _Stream()
    for i in range(0, len(text), size):
        agent._fire_stream_delta(text[i:i + size])
    agent._reset_stream_delivery_tracking()
    return "".join(agent.shown)


@pytest.mark.parametrize("dirty, clean", [
    (f"{CLEAN}{MARKER}", CLEAN),
    (f"{CLEAN}{BARE_MARKER}", CLEAN),
    (f"{CLEAN}{MARKER}\nNext line", f"{CLEAN}\nNext line"),
    (CLEAN, CLEAN),
    (f"{CLEAN}[e~", f"{CLEAN}[e~"),  # a bare non-marker tail is ordinary text
])
def test_minimax_marker_is_stripped_whole_and_streamed_across_every_chunk_size(dirty, clean):
    assert strip_minimax_markers(dirty) == clean
    for size in (1, 2, 3, 7, len(dirty)):
        assert _stream(dirty, size) == clean, size


def test_anthropic_normalize_strips_marker_from_content_and_replay_blocks():
    response = SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking="plan", signature="sig-1"),
            SimpleNamespace(type="text", text=f"{CLEAN}{MARKER}"),
            SimpleNamespace(type="tool_use", id="tool-1", name="lookup", input={"q": "x"}),
        ],
        stop_reason="tool_use",
        stop_details=None,
    )

    normalized = AnthropicTransport().normalize_response(response)

    assert normalized.content == CLEAN
    assert MARKER not in normalized.content and BARE_MARKER not in normalized.content
    assert normalized.provider_data is not None
    replay = json.dumps(normalized.provider_data, ensure_ascii=False)
    assert MARKER not in replay and BARE_MARKER not in replay
    assert "sig-1" in replay and "tool-1" in replay


def test_anthropic_stream_live_final_and_replay_are_clean():
    with patch("agent.anthropic_adapter.build_anthropic_client", return_value=MagicMock()):
        agent = _agent()
    delivered = []
    agent.stream_delta_callback = delivered.append
    response = SimpleNamespace(
        content=[SimpleNamespace(type="text", text=f"{CLEAN}{MARKER}")],
        stop_reason="end_turn",
        stop_details=None,
    )
    agent._anthropic_client.messages.stream.return_value = _stream_cm(
        response,
        [
            _event("message_start"),
            _text_delta(CLEAN),
            _text_delta("\x1b[e"),
            _text_delta("~["),
            _event("message_stop"),
        ],
    )

    raw = agent._interruptible_streaming_api_call({"model": "claude-test"})
    normalized = agent._get_transport().normalize_response(raw)

    assert "".join(delivered) == CLEAN
    assert normalized.content == CLEAN
    # The next turn's POST /v1/messages payload carries the cleaned assistant history.
    from agent.anthropic_message_convert import convert_messages_to_anthropic
    _, converted = convert_messages_to_anthropic(
        [{"role": "user", "content": "Summarise the release."},
         {"role": "assistant", "content": normalized.content},
         {"role": "user", "content": "And the owners?"}],
        base_url="https://api.anthropic.com", model="claude-test",
    )
    payload = json.dumps(converted, ensure_ascii=False)
    assert MARKER not in payload and BARE_MARKER not in payload
    assert CLEAN in payload


def test_anthropic_partial_stub_strips_marker():
    message = SimpleNamespace(
        content=[SimpleNamespace(type="text", text=f"{CLEAN}{MARKER}")],
        stop_reason=None, model="claude-test", usage=None,
    )

    stub = completed_or_drop_stub(message, saw_message_delta=False)

    assert MARKER not in stub.content[0].text
    assert stub.content[0].text == CLEAN


def test_minimax_scrubber_flush_drops_truncated_escape_only():
    scrubber = StreamingMinimaxScrubber()
    assert scrubber.feed(f"{CLEAN}\x1b[e") == CLEAN
    assert scrubber.flush() == ""
    scrubber = StreamingMinimaxScrubber()
    assert scrubber.feed(f"{CLEAN}[e") == CLEAN
    assert scrubber.flush() == "[e"
