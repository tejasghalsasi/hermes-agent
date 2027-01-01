"""Batched ``cron_job`` webhook events survive a gateway restart.

An event answered ``202 queued`` is spooled to disk before the reply: a stop while it waits behind
another run, or while its own run is in flight, leaves the record for the next adapter start to
restore (the in-flight one with a marker saying it may have been handled in part).
"""

import asyncio
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms import webhook_batch_spool
from gateway.platforms.webhook import _INSECURE_NO_AUTH, WebhookAdapter

ROUTE = {"secret": _INSECURE_NO_AUTH, "cron_job": "triage", "prompt": "ticket {id}: {title}"}


def _home() -> Path:
    return Path(os.environ["HERMES_HOME"])


def _adapter(batch):
    route = {**ROUTE, "batch": batch}
    return WebhookAdapter(PlatformConfig(enabled=True, extra={"host": "127.0.0.1", "port": 0,
                                                              "routes": {"tickets": route}}))


def _client(adapter):
    app = web.Application()
    app.router.add_post("/webhooks/{route_name}", adapter._handle_webhook)
    app.router.add_post("/webhooks/{route_name}/batch", adapter._handle_batch_control)
    return TestClient(TestServer(app))


async def _post(cli, delivery, n):
    body = json.dumps({"id": n, "title": f"issue {n}"}).encode()
    resp = await cli.post("/webhooks/tickets", data=body, headers={
        "Content-Type": "application/json", "X-GitHub-Delivery": delivery, "X-GitHub-Event": "issues"})
    return resp.status, await resp.json()


async def _wait_until(predicate, timeout=5.0):
    stop = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < stop:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return False


def _cancel_timers(adapter):
    for batch in adapter._batcher._pending.values():
        if batch.timer is not None:
            batch.timer.cancel()


def test_spool_records_states_and_bounds(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    webhook_batch_spool.enqueue(home, "tickets", "d-1", "issues", "triage", "", "ticket 1", 10.0)
    webhook_batch_spool.enqueue(home, "tickets", "d-2", "issues", "triage", "", "ticket 2", 11.0)
    assert [(r["delivery_id"], r["state"]) for r in webhook_batch_spool.load(home)] == [
        ("d-1", "queued"), ("d-2", "queued")]
    webhook_batch_spool.mark_in_flight(home, [("tickets", "d-1")])
    # A retry that reached the spool keeps the original record and its state.
    webhook_batch_spool.enqueue(home, "tickets", "d-1", "issues", "triage", "", "ticket 1", 12.0)
    assert [(r["delivery_id"], r["state"]) for r in webhook_batch_spool.load(home)] == [
        ("d-1", "in_flight"), ("d-2", "queued")]
    webhook_batch_spool.discard(home, [("tickets", "d-1")])
    assert [r["delivery_id"] for r in webhook_batch_spool.load(home)] == ["d-2"]

    monkeypatch.setattr(webhook_batch_spool, "MAX_RECORDS", 1)
    with pytest.raises(OSError):
        webhook_batch_spool.enqueue(home, "tickets", "d-3", "issues", "triage", "", "ticket 3", 13.0)
    # A spool that exists but cannot be parsed is refused, never overwritten.
    (home / webhook_batch_spool.SPOOL_FILENAME).write_text("{not json", encoding="utf-8")
    with pytest.raises(OSError):
        webhook_batch_spool.enqueue(home, "tickets", "d-3", "issues", "triage", "", "ticket 3", 13.0)
    with pytest.raises(OSError):
        webhook_batch_spool.load(home)


@pytest.mark.asyncio
async def test_queued_batch_event_is_spooled_before_202_and_restored_on_connect():
    first = _adapter({"window_seconds": 30})
    cli = _client(first)
    async with cli:
        status, reply = await _post(cli, "d-1", 1)
    assert status == 202 and reply["status"] == "queued"
    records = webhook_batch_spool.load(_home())
    assert [(r["delivery_id"], r["state"], r["prompt"]) for r in records] == [
        ("d-1", "queued", "ticket 1: issue 1")]
    _cancel_timers(first)

    fired = []

    def _execute(job_ref, extra_prompt=None):
        fired.append(extra_prompt)
        return {"claimed": True, "success": True, "error": None}

    second = _adapter({"window_seconds": 0.1})
    with patch("tools.cronjob_tools.execute_job_for_event", side_effect=_execute):
        assert await second.connect()
        try:
            assert await _wait_until(lambda: fired)
        finally:
            await second.disconnect()
    assert len(fired) == 1 and "ticket 1: issue 1" in fired[0]
    assert "already in flight" not in fired[0]
    assert webhook_batch_spool.load(_home()) == []


@pytest.mark.asyncio
async def test_in_flight_record_restores_with_the_possibly_handled_note():
    adapter = _adapter({"window_seconds": 0.1})
    home = _home()
    webhook_batch_spool.enqueue(home, "tickets", "d-7", "issues", "triage", "", "ticket 7: issue 7", time.time())
    webhook_batch_spool.mark_in_flight(home, [("tickets", "d-7")])
    fired = []

    def _execute(job_ref, extra_prompt=None):
        fired.append(extra_prompt)
        return {"claimed": True, "success": True, "error": None}

    with patch("tools.cronjob_tools.execute_job_for_event", side_effect=_execute):
        assert await adapter.connect()
        try:
            assert await _wait_until(lambda: fired)
        finally:
            await adapter.disconnect()
    assert len(fired) == 1 and "ticket 7: issue 7" in fired[0]
    assert "already in flight when the gateway stopped" in fired[0]
    assert webhook_batch_spool.load(home) == []


@pytest.mark.asyncio
async def test_unreadable_spool_returns_503_and_lets_the_provider_retry():
    adapter = _adapter({"window_seconds": 30})
    home = _home()
    spool = home / webhook_batch_spool.SPOOL_FILENAME
    spool.write_text("{not json", encoding="utf-8")
    cli = _client(adapter)
    try:
        async with cli:
            status, reply = await _post(cli, "d-1", 1)
            assert status == 503 and reply["status"] == "error"
            # The receipt was released: the same delivery is accepted once the spool is usable.
            spool.unlink()
            retry_status, retry = await _post(cli, "d-1", 1)
            assert retry_status == 202 and retry["status"] == "queued"
    finally:
        _cancel_timers(adapter)


@pytest.mark.asyncio
async def test_a_claimed_success_removes_the_record():
    adapter = _adapter({"window_seconds": 0.05})
    home = _home()
    fired = []

    def _execute(job_ref, extra_prompt=None):
        fired.append(extra_prompt)
        return {"claimed": True, "success": True, "error": None}

    with patch("tools.cronjob_tools.execute_job_for_event", side_effect=_execute):
        cli = _client(adapter)
        async with cli:
            assert (await _post(cli, "d-1", 1))[0] == 202
            assert await _wait_until(lambda: fired)
            assert await _wait_until(lambda: webhook_batch_spool.load(home) == [])
    assert len(fired) == 1


@pytest.mark.asyncio
async def test_an_unclaimed_run_releases_the_receipt_and_drops_the_record():
    adapter = _adapter({"window_seconds": 0.05})
    home = _home()
    fired = []

    def _busy(job_ref, extra_prompt=None):
        fired.append(extra_prompt)
        return {"claimed": False, "error": "already firing"}

    with patch("tools.cronjob_tools.execute_job_for_event", side_effect=_busy):
        cli = _client(adapter)
        async with cli:
            assert (await _post(cli, "d-1", 1))[0] == 202
            assert await _wait_until(lambda: fired)
            assert await _wait_until(lambda: webhook_batch_spool.load(home) == [])
            # The delivery is accepted again instead of being answered as a duplicate.
            status, reply = await _post(cli, "d-1", 1)
            assert status == 202 and reply["status"] == "queued"
    _cancel_timers(adapter)
