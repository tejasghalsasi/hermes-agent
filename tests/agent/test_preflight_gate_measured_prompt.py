"""Short transcripts whose last measured provider request is over the threshold must open
the preflight compaction gate (#181570)."""
from types import SimpleNamespace

from agent import turn_context as tc
from agent.compaction.turn.preflight_flow import CompactionOutcome
from agent.compaction.turn.turn_start import _preflight_compression
from agent.turn_context import _should_run_preflight_estimate

SHORT_MESSAGES = [{"role": "user", "content": "hi"}] * 19
PROTECT_FIRST_N = 3
PROTECT_LAST_N = 20
THRESHOLD = 12_000


def test_short_transcript_opens_gate_on_last_measured_prompt():
    # 19 < 24 and the rough text estimate is tiny, so the first two signals stay closed.
    assert _should_run_preflight_estimate(
        SHORT_MESSAGES, PROTECT_FIRST_N, PROTECT_LAST_N, THRESHOLD
    ) is False
    assert _should_run_preflight_estimate(
        SHORT_MESSAGES, PROTECT_FIRST_N, PROTECT_LAST_N, THRESHOLD, last_real_prompt_tokens=11_999
    ) is False
    assert _should_run_preflight_estimate(
        SHORT_MESSAGES, PROTECT_FIRST_N, PROTECT_LAST_N, THRESHOLD, last_real_prompt_tokens=37_985
    ) is True


def test_preflight_call_site_passes_compressors_last_real_prompt(monkeypatch):
    seen = {}

    def fake_gate(messages, protect_first_n, protect_last_n, threshold_tokens,
                  last_real_prompt_tokens=0):
        seen['args'] = (messages, protect_first_n, protect_last_n, threshold_tokens,
                        last_real_prompt_tokens)
        return False

    monkeypatch.setattr(tc, '_should_run_preflight_estimate', fake_gate)
    from agent.compaction import route_plan
    monkeypatch.setattr(
        route_plan, 'route_plan_for_agent',
        lambda agent, compressor=None: SimpleNamespace(
            protect_first_n=PROTECT_FIRST_N, protect_last_n=PROTECT_LAST_N,
            threshold_tokens=THRESHOLD, strategy='hermes',
        ),
    )
    compressor = SimpleNamespace(last_real_prompt_tokens=37_985)
    agent = SimpleNamespace(compression_enabled=True, context_compressor=compressor)
    out = CompactionOutcome(
        messages=list(SHORT_MESSAGES), active_system_prompt='system prompt',
        conversation_history=None, current_turn_user_idx=0,
    )

    _preflight_compression(agent, out, 'system prompt', None, 'task')

    assert seen['args'][4] == 37_985
    assert len(seen['args'][0]) == len(SHORT_MESSAGES)
