"""A cron run that stops at its iteration limit with only a fallback summary is incomplete, not a
success (#173950): the summary stays available, the run books a failure, and the configured
incident notification policy applies. A normal final response on the last allowed turn is still a
successful run."""

import json
from unittest.mock import MagicMock, patch

import pytest

import cron.jobs as cron_jobs
import cron.scheduler as s

_HANDOFF_RESULT = {
    "completed": False,
    "failed": False,
    "turn_exit_reason": "max_iterations_reached(2/2)",
    "final_response": "Only the first check ran.",
    "messages": [],
    "api_calls": 2,
}
_SUMMARY = _HANDOFF_RESULT["final_response"]


def _repro_verdict(result):
    """The issue's synthetic reproduction: build the deliverable response, then apply the post-run
    failure marker with the success flag a run_job result carries."""
    job = {"id": "repro", "name": "repro"}
    reply = s._final_response_from_result(result, job["id"], job["name"], object)
    return reply, s._apply_agent_failure_marker(job, True, None, reply)


def test_iteration_limit_fallback_summary_is_incomplete_not_success():
    reply, (success, error, agent_declared) = _repro_verdict(dict(_HANDOFF_RESULT))

    assert reply == _SUMMARY  # the fallback summary stays available
    assert success is False
    assert "iteration limit" in error and "max_iterations_reached(2/2)" in error
    assert agent_declared is False


@pytest.mark.parametrize("result", [
    {**_HANDOFF_RESULT, "completed": True},  # finished on the last allowed turn
    {"completed": True, "failed": False, "turn_exit_reason": "text_response(2/2)",
     "final_response": "Done.", "messages": []},
], ids=["completed-on-limit", "text-response-on-limit"])
def test_a_finished_turn_at_the_limit_stays_a_successful_run(result):
    reply, verdict = _repro_verdict(result)

    assert verdict == (True, None, False)
    assert reply == result["final_response"]


def test_run_job_books_the_iteration_limit_run_as_incomplete_and_keeps_the_summary(
    tmp_path, monkeypatch, cron_owner
):
    import run_agent
    from cron.jobs import create_job

    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))

    class Agent:
        def __init__(self, *args, **kwargs):
            pass

        def run_conversation(self, *args, **kwargs):
            return dict(_HANDOFF_RESULT)

    monkeypatch.setattr(run_agent, "AIAgent", Agent)
    monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider",
                        lambda **kwargs: {"provider": "openai", "api_key": "fixture"})

    ok, output, final, error = s.run_job(create_job(prompt="check three things", schedule="0 8 * * *"))

    assert ok is False
    assert final == _SUMMARY
    assert "iteration limit" in error and "max_iterations_reached(2/2)" in error
    assert _SUMMARY in output  # the saved run document keeps the fallback summary
    row = json.loads(s._usage_audit_path().read_text(encoding="utf-8-sig").splitlines()[-1])
    assert row["error"] == error


def _job(**overrides):
    job = {
        "id": "iteration-limit-job",
        "name": "iteration limit job",
        "prompt": "hello",
        "enabled": True,
        "state": "scheduled",
        "schedule": {"kind": "interval", "minutes": 5, "display": "every 5m"},
        "deliver": "slack:alerts",
        "model": "test-model",
        "provider": None,
        "provider_snapshot": "openrouter",
        "base_url": None,
    }
    job.update(overrides)
    return job


def test_run_one_job_applies_the_failure_policy_for_an_iteration_limit_run(
    tmp_path, monkeypatch, cron_owner
):
    """The ordinary run_one_job tail books the failure, opens the incident and sends through the
    failure lane, while the fallback summary stays in the saved run output."""
    from cron import incidents

    monkeypatch.setattr(incidents, "EXECUTIONS_FILE", tmp_path / "cron" / "executions.db")
    (tmp_path / "config.yaml").write_text(
        "platforms:\n  slack:\n    enabled: true\n    token: xoxb-test\n"
    )
    deliveries = []

    def fake_deliver(execution_id, jb, content, **kwargs):
        deliveries.append((content, kwargs))
        return {"status": "pending"}

    job = _job()
    with cron_jobs.use_cron_store(tmp_path), \
         patch("cron.scheduler._hermes_home", tmp_path), \
         patch("cron.scheduler_delivery._resolve_origin", return_value=None), \
         patch("hermes_cli.env_loader.load_hermes_dotenv"), \
         patch("hermes_cli.env_loader.reset_secret_source_cache"), \
         patch("tools.mcp.manager.discover_mcp_tools", return_value=[]), \
         patch("hermes_cli.runtime_provider.resolve_runtime_provider",
               return_value={"api_key": "test-key", "base_url": "https://example.invalid/v1",
                             "provider": "openrouter", "api_mode": "chat_completions"}), \
         patch("cron.delivery_queue.enqueue", side_effect=fake_deliver), \
         patch("run_agent.AIAgent") as mock_agent_cls:
        mock_agent = MagicMock()
        mock_agent.run_conversation.return_value = dict(_HANDOFF_RESULT)
        mock_agent_cls.return_value = mock_agent
        cron_jobs.save_jobs([job])
        s.run_one_job(dict(job))
        assert mock_agent.run_conversation.called

        saved = cron_jobs.get_job(job["id"])
        assert saved is not None
        assert saved["last_status"] == "error"
        assert saved["failure_streak"] == 1
        assert "iteration limit" in saved["last_error"]
        output_files = list(cron_jobs._job_output_dir(job["id"]).glob("*.md"))
        assert output_files and _SUMMARY in output_files[-1].read_text(encoding="utf-8-sig")

    (incident,) = incidents.list_incidents()
    assert "iteration limit" in incident["error"]
    assert len(deliveries) == 1
    content, kwargs = deliveries[0]
    assert kwargs.get("for_failure") is True
    assert "iteration limit" in content
