"""Tests for agent/spend_budget.py: the opt-in hard-stop session spend budget.

Contract under test:
- No `budgets:` config (or session_usd null/0/invalid) = no-op: every check allows.
- Below the warn threshold: allow, nothing emitted.
- At/above warn_fraction of the cap: exactly one warning per session (latch on the agent).
- At/above the cap: block with a clear user-facing message, and the session stays paused.
- `begin_iteration` ends the turn with the block message instead of calling the model.
- The real turn loop reads `budgets:` from config.yaml and blocks the next turn at the cap.
"""

from decimal import Decimal
from types import SimpleNamespace

from agent import spend_budget as sb


def _msg(verdict) -> str:
    """The verdict's user-facing message as a plain string (fails the test if absent)."""
    assert isinstance(verdict.message, str) and verdict.message, verdict
    return verdict.message


def _agent(spent=0.0, cap="10", warn="0.8", **overrides):
    budget = sb.SpendBudget(session_usd=Decimal(cap), warn_fraction=Decimal(warn)) if cap else None
    base = dict(
        _spend_budget=budget,
        session_estimated_cost_usd=spent,
        quiet_mode=True,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class TestResolveBudgetSettings:
    def test_missing_or_malformed_section_disables_the_budget(self):
        assert sb.resolve_budget_settings(None) is None
        assert sb.resolve_budget_settings("nope") is None
        assert sb.resolve_budget_settings([5]) is None
        assert sb.resolve_budget_settings({}) is None

    def test_null_or_nonpositive_session_usd_disables_the_budget(self):
        for raw in (None, 0, 0.0, -1, "-2.5", "banana", True, float("inf"), float("nan")):
            assert sb.resolve_budget_settings({"session_usd": raw}) is None, raw

    def test_numeric_cap_defaults_warn_fraction(self):
        for raw, expected in ((5, Decimal(5)), (0.25, Decimal("0.25")), ("1.50", Decimal("1.50"))):
            resolved = sb.resolve_budget_settings({"session_usd": raw})
            assert resolved == sb.SpendBudget(session_usd=expected, warn_fraction=Decimal("0.8"))

    def test_custom_warn_fraction_in_range_is_honoured(self):
        resolved = sb.resolve_budget_settings({"session_usd": 10, "warn_fraction": 0.5})
        assert resolved is not None
        assert resolved.warn_fraction == Decimal("0.5")
        assert resolved.warn_usd == Decimal("5.0")

    def test_warn_fraction_out_of_range_or_invalid_falls_back(self):
        for raw in (0, -0.1, 1.5, "banana", True, None):
            resolved = sb.resolve_budget_settings({"session_usd": 10, "warn_fraction": raw})
            assert resolved is not None
            assert resolved.warn_fraction == Decimal("0.8"), raw

    def test_shipped_default_config_is_off(self):
        from hermes_cli.config_defaults import DEFAULT_CONFIG

        section = DEFAULT_CONFIG["budgets"]
        assert sb.resolve_budget_settings(section) is None
        # A user setting only session_usd gets the documented 0.8 warn fraction.
        assert sb.resolve_budget_settings({**section, "session_usd": 5.0}) == sb.SpendBudget(
            session_usd=Decimal("5.0"), warn_fraction=Decimal("0.8")
        )


class TestCheckBeforeTurn:
    def test_no_budget_is_a_noop(self):
        for agent in (SimpleNamespace(session_estimated_cost_usd=99.0), _agent(spent=99.0, cap=None)):
            verdict = sb.check_before_turn(agent)
            assert (verdict.action, verdict.message, verdict.spent_usd, verdict.cap_usd) == (
                "allow", None, None, None,
            )

    def test_under_cap_and_under_warn_allows(self):
        verdict = sb.check_before_turn(_agent(spent=7.99))
        assert (verdict.action, verdict.message) == ("allow", None)
        assert verdict.spent_usd == Decimal("7.99") and verdict.cap_usd == Decimal(10)

    def test_warn_fires_once_at_warn_threshold(self):
        emitted = []
        agent = _agent(spent=8.0, _emit_warning=emitted.append)
        first = sb.check_before_turn(agent)
        assert first.action == "warn"
        first_message = _msg(first)
        assert "$8.00" in first_message and "$10.00" in first_message and "80%" in first_message
        assert emitted == [first_message]
        assert agent._spend_budget_warned is True
        # Warned once: later checks below the cap stay silent for this session.
        agent.session_estimated_cost_usd = 9.5
        again = sb.check_before_turn(agent)
        assert (again.action, again.message) == ("allow", None)
        assert emitted == [first_message]
        # A second session (fresh agent) warns on its own first crossing.
        other = _agent(spent=9.5, _emit_warning=emitted.append)
        assert sb.check_before_turn(other).action == "warn"
        assert len(emitted) == 2

    def test_warn_uses_safe_print_when_no_emit_warning_hook(self):
        printed = []
        agent = _agent(
            spent=8.5, quiet_mode=False,
            _safe_print=lambda *a, **k: printed.append(a[0]),
        )
        verdict = sb.check_before_turn(agent)
        assert verdict.action == "warn"
        assert len(printed) == 1 and "$8.50" in printed[0]

    def test_at_cap_blocks_with_clear_message(self):
        agent = _agent(spent=10.0)
        verdict = sb.check_before_turn(agent)
        assert verdict.action == "block"
        message = _msg(verdict)
        assert "Session spend budget reached" in message
        assert "$10.00" in message and "paused" in message
        assert agent._spend_budget_paused is True
        assert getattr(agent, "_spend_budget_warned", None) is not True  # block wins; no stale warning latch

    def test_above_cap_blocks(self):
        verdict = sb.check_before_turn(_agent(spent=12.345))
        assert verdict.action == "block"
        message = _msg(verdict)
        assert "$12.35" in message and "$10.00" in message

    def test_paused_latch_keeps_the_session_paused(self):
        agent = _agent(spent=10.0)
        assert sb.check_before_turn(agent).action == "block"
        # Even if the counter were somehow reduced, the latched pause holds.
        agent.session_estimated_cost_usd = 0.0
        again = sb.check_before_turn(agent)
        assert again.action == "block" and "paused" in _msg(again)

    def test_float_noise_at_exact_cap_still_blocks(self):
        agent = _agent(spent=0.1 + 0.1 + 0.1, cap="0.3")
        assert sb.check_before_turn(agent).action == "block"

    def test_unparsable_spend_reads_as_zero(self):
        for raw in (None, "banana", float("nan"), -5, True):
            verdict = sb.check_before_turn(_agent(spent=raw))
            assert verdict.action == "allow" and verdict.spent_usd == Decimal(0), raw


class TestRecordAfterResponse:
    def test_no_budget_is_a_noop(self):
        agent = SimpleNamespace(session_estimated_cost_usd=99.0)
        verdict = sb.record_after_response(agent)
        assert (verdict.action, verdict.message) == ("allow", None)

    def test_crossing_warn_threshold_warns_once(self):
        emitted = []
        agent = _agent(spent=8.2, _emit_warning=emitted.append)
        first = sb.record_after_response(agent)
        assert first.action == "warn" and emitted == [first.message]
        assert _msg(first).startswith("Spend budget warning:")
        # Below the threshold on another session: no warning.
        assert sb.record_after_response(_agent(spent=0.5)).action == "allow"
        # The latch lives on the agent, not the verdict.
        assert sb.record_after_response(agent).action == "allow"
        assert len(emitted) == 1
        # check_before_turn shares the latch and does not warn a second time.
        assert sb.check_before_turn(agent).action == "allow"
        assert len(emitted) == 1

    def test_below_warn_threshold_allows_without_warning(self):
        emitted = []
        verdict = sb.record_after_response(_agent(spent=7.9, _emit_warning=emitted.append))
        assert verdict.action == "allow" and emitted == []

    def test_at_cap_reports_block_without_warning(self):
        emitted = []
        agent = _agent(spent=10.0, _emit_warning=emitted.append)
        verdict = sb.record_after_response(agent)
        assert verdict.action == "block"
        assert "Session spend budget reached" in _msg(verdict)
        assert emitted == []
        assert getattr(agent, "_spend_budget_warned", None) is not True

    def test_custom_warn_fraction(self):
        agent = _agent(spent=5.0, cap="10", warn="0.5")
        assert sb.record_after_response(agent).action == "warn"

    def test_tiny_cap_formats_with_more_precision(self):
        agent = _agent(spent=0.00001, cap="0.00002", warn="0.5")
        verdict = sb.record_after_response(agent)
        assert verdict.action == "warn"
        message = _msg(verdict)
        assert "$0.00001" in message and "$0.00002" in message


def _loop_agent(spent=0.0, cap="10"):
    budget = SimpleNamespace(used=0, max_total=100, consumed=0)

    def _consume():
        budget.consumed += 1
        return True

    budget.consume = _consume
    agent = SimpleNamespace(
        _interrupt_requested=False,
        _drain_pending_redirect=lambda: None,
        _checkpoint_mgr=SimpleNamespace(new_turn=lambda: None),
        quiet_mode=True,
        iteration_budget=budget,
        max_iterations=100,
        _budget_grace_call=False,
        _spend_budget=sb.SpendBudget(session_usd=Decimal(cap)) if cap else None,
        session_estimated_cost_usd=spent,
    )
    agent._touch_activity = lambda *_a, **_k: None
    return agent


def _begin(agent, api_call_count=0):
    from agent.turn_iteration_prep import begin_iteration

    return begin_iteration(
        agent, messages=[], conversation_history=[], original_user_message="hi",
        api_call_count=api_call_count, interrupted=False, _turn_exit_reason="unknown",
    )


class TestTurnLoopWiring:
    def test_under_cap_falls_through_and_consumes_the_iteration(self):
        agent = _loop_agent(spent=1.0)
        verdict = _begin(agent)
        assert verdict.action == "fallthrough"
        assert (verdict.api_call_count, verdict.final_response) == (1, None)
        assert agent.iteration_budget.consumed == 1

    def test_no_budget_config_falls_through(self):
        agent = _loop_agent(spent=99.0, cap=None)
        verdict = _begin(agent)
        assert verdict.action == "fallthrough"
        assert verdict.api_call_count == 1

    def test_at_cap_breaks_with_the_block_message_and_no_model_call(self):
        agent = _loop_agent(spent=10.5)
        verdict = _begin(agent)
        assert verdict.action == "break"
        assert verdict._turn_exit_reason == sb.EXIT_REASON
        assert isinstance(verdict.final_response, str)
        assert "Session spend budget reached" in verdict.final_response
        assert "$10.50" in verdict.final_response and "$10.00" in verdict.final_response
        # The iteration is not consumed: no provider call was started.
        assert (verdict.api_call_count, agent.iteration_budget.consumed) == (0, 0)

    def test_exit_reason_is_not_a_failed_turn(self):
        from agent.turn_failure_copy import exit_reason_failure

        assert exit_reason_failure(sb.EXIT_REASON) is None


class TestEndToEnd:
    def test_config_budget_blocks_the_next_turn(self, fake_llm, hermes_home):
        from run_agent import AIAgent
        from tests.fakes.fake_llm_provider import Text

        hermes_home.write_config({"budgets": {"session_usd": 1.0}})
        fake_llm.push(Text(text="first answer"))
        agent = AIAgent(
            base_url=fake_llm.base_url, api_key="sk-fake-test", provider="custom", model="fake-model",
            quiet_mode=True, skip_context_files=True, skip_memory=True, enabled_toolsets=["todo"],
        )
        try:
            assert getattr(agent, "_spend_budget", None) == sb.SpendBudget(session_usd=Decimal("1.0"))
            first = agent.run_conversation("hi")
            assert first["final_response"] == "first answer"
            assert len(fake_llm.main_requests()) == 1

            agent.session_estimated_cost_usd = 1.25
            fake_llm.push(Text(text="must not be requested"))
            second = agent.run_conversation("again")
            assert second["turn_exit_reason"] == sb.EXIT_REASON
            assert "Session spend budget reached" in second["final_response"]
            assert "$1.25" in second["final_response"] and "$1.00" in second["final_response"]
            assert second["api_calls"] == 0
            assert len(fake_llm.main_requests()) == 1  # no provider call was made
        finally:
            agent.close()

    def test_without_budget_config_the_agent_runs_normally(self, fake_llm, hermes_home):
        from run_agent import AIAgent
        from tests.fakes.fake_llm_provider import Text

        fake_llm.push(Text(text="hello"))
        agent = AIAgent(
            base_url=fake_llm.base_url, api_key="sk-fake-test", provider="custom", model="fake-model",
            quiet_mode=True, skip_context_files=True, skip_memory=True, enabled_toolsets=["todo"],
        )
        try:
            assert getattr(agent, "_spend_budget", "unset") is None
            result = agent.run_conversation("hi")
            assert result["final_response"] == "hello"
            assert result["turn_exit_reason"] != sb.EXIT_REASON
        finally:
            agent.close()
