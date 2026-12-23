"""Tests for the shared delegation token budget (agent/delegation_budget.py)."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from agent import delegation_budget as budget


@pytest.fixture(autouse=True)
def _budget_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


class _Agent:
    """Minimal stand-in for the attributes the gate reads."""

    def __init__(self, batch=None, cap=0, warned=False):
        self._delegation_id = batch
        self._delegation_token_budget = cap
        self._delegation_budget_warned = warned


def test_budget_path_sits_next_to_the_board_and_sanitizes(tmp_path):
    path = budget.budget_path("batch/../weird id")
    assert path.parent == tmp_path / "delegation-boards"
    assert path.name == "batch_.._weird_id.budget.json"
    with pytest.raises(ValueError):
        budget.budget_path("")


def test_resolve_token_budget_accepts_positive_ints_and_rejects_junk():
    assert budget.resolve_token_budget(50000) == 50000
    assert budget.resolve_token_budget("120000") == 120000
    assert budget.resolve_token_budget("1_000") == 1000
    for raw in (None, 0, -5, True, False, "", "abc", "10k"):
        assert budget.resolve_token_budget(raw) == 0, raw
    assert budget.resolve_token_budget(250.5) == 250


def test_record_tokens_accumulates_per_batch_and_ignores_non_positive():
    assert budget.tokens_used("b1") == 0
    assert budget.record_tokens("b1", 100) == 100
    assert budget.record_tokens("b1", 250) == 350
    assert budget.tokens_used("b1") == 350
    assert budget.tokens_used("b2") == 0
    for bad in (0, -10, True, "500", None):
        assert budget.record_tokens("b1", bad) == 350, bad
    saved = json.loads(budget.budget_path("b1").read_text())
    assert saved == {"tokens": 350, "calls": 2}


def test_record_tokens_counts_parallel_writers_without_losing_adds():
    threads = [threading.Thread(target=budget.record_tokens, args=("b1", 10)) for _ in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert budget.tokens_used("b1") == 400


def test_corrupt_or_missing_ledger_reads_as_zero_and_can_be_rewritten():
    path = budget.budget_path("b1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert budget.tokens_used("b1") == 0
    assert budget.record_tokens("b1", 7) == 7
    assert budget.tokens_used("b1") == 7
    path.write_text(json.dumps({"tokens": "lots"}), encoding="utf-8")
    assert budget.tokens_used("b1") == 0
    assert budget.record_tokens("b1", 3) == 3


def test_token_budget_state_walks_ok_warn_exhausted():
    assert budget.token_budget_state("b1", 0, 0.8) == budget.STATE_OK
    budget.record_tokens("b1", 50)
    assert budget.token_budget_state("b1", 1000, 0.8) == budget.STATE_OK
    budget.record_tokens("b1", 750)
    assert budget.token_budget_state("b1", 1000, 0.8) == budget.STATE_WARN
    budget.record_tokens("b1", 200)
    assert budget.token_budget_state("b1", 1000, 0.8) == budget.STATE_EXHAUSTED
    # No usable warn ratio: only the hard cap matters.
    assert budget.token_budget_state("b1", 2000, None) == budget.STATE_OK
    budget.record_tokens("b1", 1)
    assert budget.token_budget_state("b1", 1000, "bogus") == budget.STATE_EXHAUSTED


def test_exhausted_predicate_needs_cap_and_batch_and_only_fires_at_the_cap():
    budget.record_tokens("b1", 900)
    assert not budget.delegation_budget_exhausted(_Agent(batch="b1", cap=0))
    assert not budget.delegation_budget_exhausted(_Agent(batch=None, cap=1000))
    assert not budget.delegation_budget_exhausted(_Agent(batch="b1", cap=1000))
    assert budget.delegation_budget_exhausted(_Agent(batch="b1", cap=900))
    assert budget.delegation_budget_exhausted(_Agent(batch="b1", cap=500))
    # A sibling batch with no spend is not gated by b1's spend.
    assert not budget.delegation_budget_exhausted(_Agent(batch="b2", cap=500))


def test_budget_warning_due_latches_once_and_needs_a_threshold():
    budget.record_tokens("b1", 400)
    agent = _Agent(batch="b1", cap=500)
    assert budget.budget_warning_due(agent, None) is False
    assert agent._delegation_budget_warned is False
    assert budget.budget_warning_due(agent, 0.5) is True
    assert agent._delegation_budget_warned is True
    assert budget.budget_warning_due(agent, 0.5) is False
    assert budget.budget_warning_due(_Agent(batch="b2", cap=500), 0.5) is False
    assert budget.budget_warning_due(_Agent(batch="b1", cap=0), 0.5) is False
    # Already warned agents stay quiet; a fresh agent on an exhausted batch still hears once.
    budget.record_tokens("b1", 200)
    fresh = _Agent(batch="b1", cap=500)
    assert budget.budget_warning_due(fresh, 0.5) is True


class _UsageAgent:
    """Minimal stand-in for the session counters add_session_usage folds into."""

    def __init__(self, batch=None):
        self._delegation_id = batch
        for name in ("session_prompt_tokens", "session_completion_tokens", "session_total_tokens",
                     "session_input_tokens", "session_output_tokens", "session_cache_read_tokens",
                     "session_cache_write_tokens", "session_reasoning_tokens"):
            setattr(self, name, 0)


_USAGE = SimpleNamespace(input_tokens=700, output_tokens=300, cache_read_tokens=0,
                         cache_write_tokens=0, reasoning_tokens=0)


def test_add_session_usage_records_a_delegated_child_in_its_batch_ledger():
    from agent.turn_usage import add_session_usage

    child = _UsageAgent(batch="b1")
    add_session_usage(child, _USAGE, prompt_tokens=700, completion_tokens=300, total_tokens=1000)
    add_session_usage(child, _USAGE, prompt_tokens=700, completion_tokens=300, total_tokens=1000)
    assert child.session_total_tokens == 2000
    assert budget.tokens_used("b1") == 2000

    parent = _UsageAgent(batch=None)
    add_session_usage(parent, _USAGE, prompt_tokens=700, completion_tokens=300, total_tokens=1000)
    assert parent.session_total_tokens == 1000
    assert budget.tokens_used("b1") == 2000  # the parent has no batch and adds nothing


def test_add_session_usage_keeps_session_totals_when_the_ledger_write_fails(monkeypatch):
    from agent.turn_usage import add_session_usage

    def boom(batch_id, tokens):
        raise OSError("disk full")

    monkeypatch.setattr(budget, "record_tokens", boom)
    child = _UsageAgent(batch="b1")
    add_session_usage(child, _USAGE, prompt_tokens=700, completion_tokens=300, total_tokens=1000)
    assert child.session_total_tokens == 1000


def _loop_agent(batch=None, cap=0):
    return SimpleNamespace(
        _drain_pending_redirect=lambda: None,
        _checkpoint_mgr=SimpleNamespace(new_turn=lambda: None),
        _interrupt_requested=False, quiet_mode=True,
        _delegation_id=batch, _delegation_token_budget=cap,
        _budget_grace_call=False,
        iteration_budget=SimpleNamespace(consume=lambda: True),
        _touch_activity=lambda *args, **kwargs: None,
    )


def _begin(agent):
    from agent.turn_iteration_prep import begin_iteration
    return begin_iteration(
        agent, messages=[], conversation_history=[], original_user_message="hi",
        api_call_count=0, interrupted=False, _turn_exit_reason="unknown",
    )


def test_begin_iteration_stops_a_child_at_the_shared_batch_cap():
    budget.record_tokens("b1", 600)
    under = _loop_agent(batch="b1", cap=1000)
    verdict = _begin(under)
    assert (verdict.action, verdict.api_call_count) == ("fallthrough", 1)

    budget.record_tokens("b1", 400)
    over = _loop_agent(batch="b1", cap=1000)
    verdict = _begin(over)
    assert (verdict.action, verdict._turn_exit_reason) == ("break", "delegation_token_budget_exhausted")

    # Off (cap 0) and the parent (no batch) are never gated, however much the batch spent.
    assert _begin(_loop_agent(batch="b1", cap=0)).action == "fallthrough"
    assert _begin(_loop_agent(batch=None, cap=1000)).action == "fallthrough"


def test_delegation_budget_warning_is_appended_once_at_the_warn_ratio():
    from agent.turn_iteration_prep import _maybe_inject_delegation_budget_warning

    budget.record_tokens("b1", 400)
    agent = _Agent(batch="b1", cap=500)
    agent._delegation_token_budget_warn_ratio = 0.8
    messages = [{"role": "tool", "content": "ok"}]
    assert _maybe_inject_delegation_budget_warning(agent, messages) is True
    assert messages[-1]["content"].startswith("ok")
    assert "400 of 500" in messages[-1]["content"]
    assert _maybe_inject_delegation_budget_warning(agent, [{"role": "tool", "content": "ok"}]) is False

    # A non-tool tail is skipped without latching; multimodal content gets a text block.
    fresh = _Agent(batch="b1", cap=500)
    fresh._delegation_token_budget_warn_ratio = 0.8
    assert _maybe_inject_delegation_budget_warning(fresh, [{"role": "assistant", "content": "x"}]) is False
    assert fresh._delegation_budget_warned is False
    blocks = [{"type": "text", "text": "ok"}]
    messages = [{"role": "tool", "content": blocks}]
    assert _maybe_inject_delegation_budget_warning(fresh, messages) is True
    assert messages[-1]["content"][-1]["text"].startswith("[SYSTEM NOTICE - delegation token budget]")
    assert messages[-1]["content"][0] == {"type": "text", "text": "ok"}


def test_token_budget_config_readers_and_defaults(monkeypatch):
    from agent.subagents import config as subagent_config
    from hermes_cli.config_defaults import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["delegation"]["token_budget"] == 0
    assert DEFAULT_CONFIG["delegation"]["token_budget_warn_ratio"] == 0.8

    monkeypatch.setattr(subagent_config, "_load_config",
                        lambda: {"token_budget": "50_000", "token_budget_warn_ratio": 0.5})
    assert subagent_config._get_token_budget() == 50000
    assert subagent_config._get_token_budget_warn_ratio() == 0.5

    monkeypatch.setattr(subagent_config, "_load_config", lambda: {"token_budget": "lots"})
    assert subagent_config._get_token_budget() == 0
    assert subagent_config._get_token_budget_warn_ratio() == 0.8

    monkeypatch.setattr(subagent_config, "_load_config",
                        lambda: {"token_budget": -5, "token_budget_warn_ratio": "bogus"})
    assert subagent_config._get_token_budget() == 0
    assert subagent_config._get_token_budget_warn_ratio() is None
