"""A parked profile's store stays closed: no idle-gate probe reopens it after unserve (#180911).

``_unserve_profile`` retires the profile's authority, releases its stores and clears the per-home
caches (``home_retirement``). A watcher tick that resolved its scopes before that finished then
probes the parked home through ``gateway.run_idle_gates`` → ``hermes_cli.goals.manager.
_get_session_db``, which misses its cleared cache and opens a fresh writer handle on the parked
``state.db`` — the store stays open (state.db, -wal, -shm fds) after the park.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from hermes_constants import reset_hermes_home_override, set_hermes_home_override
from tests.gateway import test_profile_reserve_reopen_warning as _reserve

served = _reserve.served

pytestmark = [pytest.mark.platforms("linux")]


def _open_store_fds(home: Path) -> list[str]:
    """Every fd this process holds on *home*'s state.db family (POSIX /proc view)."""
    needle = str(home.resolve())
    found = []
    for name in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            continue
        if needle in target and "state.db" in target:
            found.append(target)
    return found


@pytest.mark.asyncio
async def test_a_stale_idle_gate_scope_does_not_reopen_a_parked_profiles_store(served):
    import home_retirement
    from gateway.run_idle_gates import profile_has_active_loop, scopes_with_work
    from gateway.run_runtime import initialize_gateway_runtime
    from hermes_cli.goals.manager import _DB_CACHE

    runner, alpha = served
    await initialize_gateway_runtime(runner)
    await runner._unserve_profile("alpha", alpha)
    assert _open_store_fds(alpha) == []
    assert str(alpha) not in _DB_CACHE

    # A watcher tick holding the scope list it resolved before the unserve finished: the gate
    # must not open (and cache) a store for a home this process no longer serves.
    await scopes_with_work(runner, [("alpha", alpha)], profile_has_active_loop)
    assert _open_store_fds(alpha) == []
    assert str(alpha) not in _DB_CACHE
    assert home_retirement.is_retired(alpha)


@pytest.mark.asyncio
async def test_a_retired_home_gets_no_goals_store_until_it_is_renewed(served):
    import home_retirement
    from gateway.run_runtime import initialize_gateway_runtime
    from hermes_cli.goals.manager import _DB_CACHE, _get_session_db

    runner, alpha = served
    await initialize_gateway_runtime(runner)
    await runner._unserve_profile("alpha", alpha)
    token = set_hermes_home_override(str(alpha))
    try:
        assert await asyncio.to_thread(_get_session_db) is None
        assert str(alpha) not in _DB_CACHE
        home_retirement.renew(alpha)
        assert not home_retirement.is_retired(alpha)
        db = await asyncio.to_thread(_get_session_db)
        assert db is not None
        _DB_CACHE.pop(str(alpha), None)
        db.close()
    finally:
        reset_hermes_home_override(token)
