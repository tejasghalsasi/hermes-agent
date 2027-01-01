"""session.interrupt and session.steer stale_generation refusals carry the owner's current
execution_generation (and revision), matching session.mutate's refusal payload (#181576)."""
import asyncio

import pytest

from tests.gateway.test_prompt_queued_controls import Turn, _call, _connection, interactive
from tests.gateway.test_session_authority_cancel_settlement import REF, _authority, _submit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('method', 'extra'),
    [
        ('session.interrupt', {'hold_queue': False}),
        ('session.steer', {'text': 'late correction'}),
    ],
)
async def test_stale_generation_refusal_carries_current_generation(tmp_path, monkeypatch, method, extra):
    _db, authority = _authority(tmp_path, monkeypatch)
    interactive(authority.persistence)
    turn = Turn(monkeypatch)
    await _submit(authority, 'running')
    await asyncio.wait_for(turn.claimed.wait(), 30)
    try:
        handle = authority._handle(REF)
        generation = handle.execution_generation
        conn = _connection(authority)

        reply = await _call(conn, method, execution_generation=generation + 1, **extra)

        assert 'error' in reply, reply
        data = reply['error']['data']
        assert data['reason'] == 'stale_generation'
        assert data['execution_generation'] == generation
        assert data['revision'] == handle.revision
    finally:
        turn.release.set()
        task = authority.sessions['s'].task
        if task is not None:
            await asyncio.wait_for(task, 30)
