"""Fault isolation for the cron tick's next-run computations (#174196).

A single job whose next-run computation raises used to abort the whole scheduler tick: every
other due job was skipped and the same error repeated every minute while the gateway looked
healthy. The trigger seen in the wild was a poisoned ``re`` pattern cache: ``re._compile``
returned a coroutine for a croniter expansion pattern, so every croniter parse raised
``AttributeError`` until a restart cleared the process.

``compute_next_run`` now purges the regex cache and retries once on AttributeError, and
``advance_next_runs`` isolates a per-job compute failure so the tick drops only that job
instead of failing for its siblings.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta

import pytest

from cron import jobs as cron_jobs
from cron.jobs import (
    _hermes_now,
    advance_next_runs,
    compute_next_run,
    create_job,
    get_job,
    load_jobs,
    save_jobs,
)

# The pattern croniter passes to re.sub when expanding a "*/N" field. The incident poisoned
# exactly this entry, so poisoning it here reproduces the AttributeError deterministically.
CRONITER_STEP_PATTERN = r"^\*(\/.+)$"


def _poison_re_cache(pattern: str):
    """Store a coroutine where the compiled pattern belongs (as the wild incident did)."""
    if not hasattr(re, "_cache"):
        pytest.skip("this Python's re module does not expose its pattern cache")
    real_purge_caches = [getattr(re, name, None) for name in ("_cache", "_cache2")]
    caches = [c for c in real_purge_caches if isinstance(c, dict)]
    if not caches:
        pytest.skip("this Python's re module does not expose its pattern cache")

    async def _never_awaited():
        pass

    poison = _never_awaited()
    key = (str, pattern, 0)
    for cache in caches:
        cache[key] = poison
    return poison


def _next_run_at(job_id: str) -> str:
    job = get_job(job_id)
    assert job is not None
    return job["next_run_at"]


def _backdate_all(minutes: int = 5) -> str:
    old = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
    jobs = load_jobs()
    for job in jobs:
        job["next_run_at"] = old
    save_jobs(jobs)
    return old


class TestComputeNextRunRecoversFromPoisonedReCache:
    def test_poisoned_re_cache_is_purged_and_the_parse_retried(self, hermes_home, caplog):
        re.purge()
        poison = _poison_re_cache(CRONITER_STEP_PATTERN)
        try:
            with caplog.at_level(logging.WARNING, logger="cron.jobs"):
                nxt = compute_next_run(
                    {"kind": "cron", "expr": "*/5 * * * *"}, _hermes_now().isoformat())
        finally:
            poison.close()
            re.purge()
        assert nxt is not None
        assert datetime.fromisoformat(nxt) > datetime.fromisoformat(_hermes_now().isoformat())
        assert "purging the re pattern cache" in caplog.text

    def test_a_persistent_attribute_error_is_raised_after_one_retry(self, hermes_home, monkeypatch):
        calls = {"n": 0}

        class _BrokenCroniter:
            def __init__(self, *_a, **_kw):
                calls["n"] += 1
                raise AttributeError("'coroutine' object has no attribute 'sub'")

        purges = []
        real_purge = re.purge
        monkeypatch.setattr(cron_jobs, "croniter", _BrokenCroniter, raising=False)
        monkeypatch.setattr(cron_jobs, "HAS_CRONITER", True)
        monkeypatch.setattr(cron_jobs.re, "purge", lambda: (purges.append(1), real_purge())[1])

        with pytest.raises(AttributeError, match="coroutine"):
            compute_next_run({"kind": "cron", "expr": "0 9 * * *"}, _hermes_now().isoformat())
        assert calls["n"] == 2
        assert len(purges) == 1


class TestAdvanceNextRunsIsolatesAFailingJob:
    def _seed_pair(self) -> tuple[dict, dict, str]:
        bad = create_job(prompt="cron job", schedule="0 9 * * *", name="bad-cron")
        good = create_job(prompt="interval job", schedule="every 1h", name="good-interval")
        old = _backdate_all()
        return bad, good, old

    def test_advance_skips_the_failing_job_and_advances_its_sibling(self, hermes_home, monkeypatch):
        bad, good, old = self._seed_pair()
        real_compute = cron_jobs.compute_next_run

        def flaky(schedule, last_run_at=None, **kwargs):
            if schedule.get("kind") == "cron":
                raise AttributeError("'coroutine' object has no attribute 'sub'")
            return real_compute(schedule, last_run_at, **kwargs)

        monkeypatch.setattr(cron_jobs, "compute_next_run", flaky)
        skipped: set = set()
        advanced = advance_next_runs([bad["id"], good["id"]], skipped=skipped)

        assert advanced == 1
        assert skipped == {bad["id"]}
        assert _next_run_at(bad["id"]) == old
        assert _next_run_at(good["id"]) != old

    def test_tick_drops_the_unadvanced_job_and_keeps_the_healthy_one(self, hermes_home, monkeypatch):
        from cron.scheduler_tick import _advance_or_drop_recurring
        import cron.scheduler as sched

        bad, good, old = self._seed_pair()
        real_compute = cron_jobs.compute_next_run

        def flaky(schedule, last_run_at=None, **kwargs):
            if schedule.get("kind") == "cron":
                raise AttributeError("'coroutine' object has no attribute 'sub'")
            return real_compute(schedule, last_run_at, **kwargs)

        monkeypatch.setattr(cron_jobs, "compute_next_run", flaky)
        due_jobs = load_jobs()
        kept = _advance_or_drop_recurring(sched, due_jobs)

        assert [job["id"] for job in kept] == [good["id"]]
        assert _next_run_at(bad["id"]) == old
        assert _next_run_at(good["id"]) != old

    def test_tick_recovers_when_the_re_cache_is_poisoned(self, hermes_home):
        from cron.scheduler_tick import _advance_or_drop_recurring
        import cron.scheduler as sched

        create_job(prompt="cron job", schedule="*/5 * * * *", name="cron-job")
        create_job(prompt="interval job", schedule="every 1h", name="interval-job")
        old = _backdate_all()
        due_jobs = load_jobs()

        re.purge()
        poison = _poison_re_cache(CRONITER_STEP_PATTERN)
        try:
            kept = _advance_or_drop_recurring(sched, due_jobs)
        finally:
            poison.close()
            re.purge()

        assert {job["id"] for job in kept} == {job["id"] for job in due_jobs}
        assert all(_next_run_at(job["id"]) != old for job in due_jobs)
