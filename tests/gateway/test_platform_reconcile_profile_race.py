"""A profile rename that unserves the name while a reconcile waits for the lock answers, never KeyErrors."""

import asyncio

import pytest


@pytest.mark.asyncio
async def test_profile_unserved_while_waiting_for_the_lock_answers_not_served(tmp_path):
    from gateway.run_profile_reconcile import GatewayProfileReconcileMixin

    class Runner(GatewayProfileReconcileMixin):
        _running = True
        _primary_profile_name = "default"
        _profile_reconcile_lock = None
        _platform_change_ledger = None
        _served_profile_signatures = {}
        _profile_adapters = {}

        def _primary_resource_claims(self, active):
            return {}

        async def _start_one_profile_adapters(self, name, home, claimed):
            return 0

    runner = Runner()
    runner._served_profile_homes = {
        "default": tmp_path / "data",
        "old": tmp_path / "data" / "profiles" / "old",
    }
    async with runner._reconcile_lock():  # the rename's unserve pass holds the lock
        task = asyncio.create_task(runner.reconcile_profile_platforms("old", reason="plugin-loaded"))
        await asyncio.sleep(0)  # past the served check, queued on the lock
        runner._served_profile_homes = {"default": tmp_path / "data"}  # the pass unserves "old"
    result = await task
    assert result == {"applied": False, "error": "profile 'old' is not served by this gateway"}
