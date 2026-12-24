"""A corrupt session_admissions payload_json/lineage_json row refuses as storage_unavailable, not JSONDecodeError (#175634)."""

from __future__ import annotations

import pytest

from persistence.conversation.sessions import NewSession
from persistence.core.errors import AuthorityRefusal
from persistence.sqlite.authority._admission_store import (
    admit_session_input, claim_session_input, get_session_admission, rehome_queued_inputs,
    resolve_unknown_session_input, retarget_local_automation, return_session_claim, settle_session_input,
)
from persistence.sqlite.authority._runtime_ends import begin_runtime_epoch


def _boot(store, *session_ids):
    for session_id in ('s', *session_ids):
        store.sessions.create(NewSession(session_id=session_id, source='test'))
    holder = store.holder()
    return holder, begin_runtime_epoch(holder, instance_id='boot')


def _admit(holder, epoch, request_id, payload=None, principal_id='human', session_id='s'):
    row, _ = admit_session_input(holder, epoch=epoch, principal_id=principal_id, session_id=session_id,
                                 request_id=request_id, payload=payload or {'text': request_id})
    return row


def _corrupt(holder, admission_id, column):
    holder._conn.execute(f"UPDATE session_admissions SET {column}='{{bad' WHERE admission_id=?", (admission_id,))


def _storage_unavailable(call):
    with pytest.raises(AuthorityRefusal) as exc:
        call()
    assert exc.value.reason == 'storage_unavailable'


def test_return_claim_reads_the_claim_and_refuses_corrupt_lineage(store):
    holder, epoch = _boot(store)
    row = _admit(holder, epoch, 'r1')
    claimed = claim_session_input(holder, epoch=epoch, session_id='s')
    call = lambda: return_session_claim(holder, epoch=epoch, admission_id=row['admission_id'],
                                        generation=claimed['generation'], queued_owner_epoch=epoch)
    _corrupt(holder, row['admission_id'], 'lineage_json')
    _storage_unavailable(call)


def test_settle_refuses_corrupt_lineage(store):
    holder, epoch = _boot(store)
    row = _admit(holder, epoch, 'r1')
    claimed = claim_session_input(holder, epoch=epoch, session_id='s')
    _corrupt(holder, row['admission_id'], 'lineage_json')
    _storage_unavailable(lambda: settle_session_input(holder, epoch=epoch, admission_id=row['admission_id'],
                                                       generation=claimed['generation'], outcome='completed'))


def test_settle_refuses_corrupt_payload_with_a_result(store):
    holder, epoch = _boot(store)
    row = _admit(holder, epoch, 'r1', payload={'text': 'hello'})
    claimed = claim_session_input(holder, epoch=epoch, session_id='s')
    _corrupt(holder, row['admission_id'], 'payload_json')
    _storage_unavailable(lambda: settle_session_input(
        holder, epoch=epoch, admission_id=row['admission_id'], generation=claimed['generation'],
        outcome='completed', result={'result': {'final_response': 'done'}}))


def test_resolve_unknown_refuses_corrupt_payload(store):
    holder, epoch = _boot(store)
    row = _admit(holder, epoch, 'r1')
    claimed = claim_session_input(holder, epoch=epoch, session_id='s')
    holder._conn.execute("UPDATE session_admissions SET status='unknown' WHERE admission_id=?",
                         (row['admission_id'],))
    _corrupt(holder, row['admission_id'], 'payload_json')
    _storage_unavailable(lambda: resolve_unknown_session_input(
        holder, epoch=epoch, admission_id=row['admission_id'], generation=claimed['generation']))


def test_rehome_refuses_corrupt_payload(store):
    holder, epoch = _boot(store, 's2')
    row = _admit(holder, epoch, 'r1')
    _corrupt(holder, row['admission_id'], 'payload_json')
    _storage_unavailable(lambda: rehome_queued_inputs(holder, epoch=epoch, old_session_id='s',
                                                       new_session_id='s2', principal_prefix='human'))


def test_rehome_moves_a_clean_queued_row(store):
    holder, epoch = _boot(store, 's2')
    row = _admit(holder, epoch, 'r1')
    assert rehome_queued_inputs(holder, epoch=epoch, old_session_id='s', new_session_id='s2',
                                principal_prefix='human') == [row['admission_id']]


def test_retarget_refuses_corrupt_payload(store):
    holder, epoch = _boot(store, 'new-target')
    row = _admit(holder, epoch, 'r1', payload={'local_automation_v1': {'target': 'old-target'}})
    _corrupt(holder, row['admission_id'], 'payload_json')
    _storage_unavailable(lambda: retarget_local_automation(
        holder, epoch=epoch, session_id='s', principal_id='human', old_targets=['old-target'],
        new_target='new-target'))


def test_get_refuses_corrupt_payload(store):
    holder, epoch = _boot(store)
    row = _admit(holder, epoch, 'r1')
    _corrupt(holder, row['admission_id'], 'payload_json')
    _storage_unavailable(lambda: get_session_admission(holder, admission_id=row['admission_id']))
