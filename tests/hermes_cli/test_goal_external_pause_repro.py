"""#177419 repro: an observable external/agent handoff must not look like a human-only pause."""
import json
from pathlib import Path
from unittest.mock import patch

from hermes_cli.goals import manager as goals


def _hold_home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    (tmp_path / ".hermes").mkdir()
    goals._DB_CACHE.clear()


def test_external_wait_pause_does_not_read_as_waiting_on_you(tmp_path, monkeypatch):
    _hold_home(tmp_path, monkeypatch)
    mgr = goals.GoalManager(session_id="external-wait")
    mgr.set("Publish a verified inventory")
    reason = "Read the coordinator agent's availability result in work record 18"
    report = "The coordinator agent owns the lookup; its result will appear in work record 18."
    with patch.object(goals, "judge_goal", return_value=("needs_external", reason, False, None, False)):
        decision = mgr.evaluate_after_turn(report)
    assert decision["verdict"] == "needs_external"
    assert "waiting on you" not in decision["message"]
    assert mgr.state.paused_reason == f"waiting for evidence: {reason}"
    assert mgr.state.next_blocker_check_at > 0

    restored = goals.GoalManager(session_id="external-wait")
    assert "waiting on you" not in restored.status_line()
    assert reason in restored.status_line()
    restored.state.next_blocker_check_at = 1.0
    probe = restored.start_blocker_verify()
    assert probe["should_continue"] is True and reason in probe["continuation_prompt"]


def test_needs_user_and_legacy_external_prefix_stay_distinct(tmp_path, monkeypatch):
    _hold_home(tmp_path, monkeypatch)
    mgr = goals.GoalManager(session_id="approval-wait")
    mgr.set("Publish after approval")
    reason = "The coordinator agent needs permission to publish"
    with patch.object(goals, "judge_goal", return_value=("needs_user", reason, False, None, False)):
        decision = mgr.evaluate_after_turn("Waiting for approval.")
    assert "waiting on you" in decision["message"]
    assert mgr.state.paused_reason.startswith("waiting on you: ")
    assert not mgr.state.next_blocker_check_at

    # Older releases used the human prefix even for an external verdict; restore separates it.
    mgr.state.last_verdict = "needs_external"
    mgr.state.paused_reason = "waiting on you: check work record 18"
    mgr.state.next_blocker_check_at = 1.0
    goals.save_goal(mgr.session_id, mgr.state)
    restored = goals.GoalManager(session_id=mgr.session_id)
    assert restored.state.paused_reason == "waiting for evidence: check work record 18"
    assert restored.start_blocker_verify()["reason"] == "check work record 18"


def test_judge_prompt_names_agent_owned_shared_record_handoff():
    assert "shared record" in goals._JUDGE_POLICY
    assert "another agent" in goals._JUDGE_POLICY
