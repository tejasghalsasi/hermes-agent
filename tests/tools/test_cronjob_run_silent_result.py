"""A silent manual cron run is recorded without putting a result in the invoking chat.

``cronjob(action='run')`` runs a job in the background and re-enters the invoking conversation
with an async-delegation completion when it finishes. A silent run (``[SILENT]``, a monitor
``no_change`` tick, an empty/gated script) has no result to report: its completion must be
recorded as delivered and never queued as a chat notice / async-result card. The run itself stays
reachable from the routine's run history and the Inbox.
"""

from unittest.mock import patch

from agent.subagents import background as ad
from terminal_backends.process_registry import process_registry
from tools.cronjob_tools import _manual_run_completion


def _completion(refreshed, *, excerpt="[SILENT]", success=True, deliver="local"):
    with patch("tools.cronjob_tools.get_job", return_value=refreshed), \
         patch("tools.cronjob_tools._latest_job_output_excerpt", return_value=excerpt):
        return _manual_run_completion(
            {"success": success}, "job-1", "nightly", deliver, 0.0, None
        )


def test_silent_manual_run_completion_is_marked_silent_and_omits_the_output():
    out = _completion({
        "last_status": "ok",
        "last_error": None,
        "last_run_silent": True,
    })

    assert out["silent_result"] is True
    assert "JOB OUTPUT" not in out["summary"]
    assert "[SILENT]" not in out["summary"]
    assert "silent run — nothing to deliver" in out["summary"]


def test_non_silent_manual_run_keeps_its_output_and_is_delivered():
    out = _completion(
        {"last_status": "ok", "last_error": None, "last_run_silent": False},
        excerpt="THE REPORT",
    )

    assert "silent_result" not in out
    assert "--- JOB OUTPUT ---" in out["summary"]
    assert "THE REPORT" in out["summary"]


def test_unknown_silence_flag_is_treated_as_a_visible_result():
    """Jobs recorded before ``last_run_silent`` existed must keep the old visible completion."""
    out = _completion({"last_status": "ok", "last_error": None}, excerpt="THE REPORT")

    assert "silent_result" not in out
    assert "THE REPORT" in out["summary"]


def test_completion_event_marks_a_silent_result_silent():
    record = {"delegation_id": "deleg-1", "goal": "Manual run of cron job 'nightly' (job-1)"}
    evt, result, silent = ad.completion_event(
        record,
        {"status": "completed", "summary": "Cron job 'nightly' (job-1) finished its manual run.",
         "silent_result": True},
        "completed",
    )

    assert silent is True
    assert evt["type"] == "async_delegation"
    assert result["silent_result"] is True


def test_completion_event_keeps_a_visible_result_visible():
    record = {"delegation_id": "deleg-2", "goal": "Manual run of cron job 'nightly' (job-1)"}
    _evt, _result, silent = ad.completion_event(
        record,
        {"status": "completed", "summary": "THE REPORT"},
        "completed",
    )

    assert silent is False


def test_push_completion_event_drops_a_silent_result_but_persists_it(monkeypatch):
    pushed, persisted = [], []

    class _Queue:
        def put(self, evt):
            pushed.append(evt)

    monkeypatch.setattr(process_registry, "completion_queue", _Queue())
    monkeypatch.setattr(
        ad,
        "_persist_completion",
        lambda event, result, *, delivery="pending": persisted.append((event, result, delivery)),
    )
    ad._push_completion_event(
        {"delegation_id": "deleg-3", "goal": "Manual run of cron job 'nightly' (job-1)"},
        {"status": "completed", "summary": "Cron job finished.", "silent_result": True},
        "completed",
    )

    assert pushed == []
    assert len(persisted) == 1
    assert persisted[0][2] == "delivered"
    assert persisted[0][1]["silent_result"] is True


def test_push_completion_event_still_queues_a_visible_result(monkeypatch):
    pushed, persisted = [], []

    class _Queue:
        def put(self, evt):
            pushed.append(evt)

    monkeypatch.setattr(process_registry, "completion_queue", _Queue())
    monkeypatch.setattr(
        ad,
        "_persist_completion",
        lambda event, result, *, delivery="pending": persisted.append((event, result, delivery)),
    )
    ad._push_completion_event(
        {"delegation_id": "deleg-4", "goal": "Manual run of cron job 'nightly' (job-1)"},
        {"status": "completed", "summary": "THE REPORT"},
        "completed",
    )

    assert len(pushed) == 1
    assert pushed[0]["delegation_id"] == "deleg-4"
    assert persisted[0][2] == "pending"
