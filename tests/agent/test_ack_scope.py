"""#181019: retrying a committed current-turn batch with a caller-supplied UID must not duplicate.

A flush that commits and loses its acknowledgement is retried with the same dicts; the retry must
insert nothing for the rows the first attempt already stored. The no-supplied-uid control covers
the ordinary reservation path; the supplied/tagged cases cover a caller-supplied uid (owned or
not) on a current-turn row, where ``_reserve_batch_uids`` used to skip the whole batch.
"""
import pytest
from agent.session_persistence import SessionPersistenceMixin
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_seed import seed_session
from tests.fixtures.storage_read import transcript_rows


class Agent(SessionPersistenceMixin):
    def __init__(self, db, sid):
        self.session_id = sid
        self.persistence = self._session_db = db
        self._session_db_created = True
        self._last_flushed_db_idx = 0
        self._flushed_db_message_ids = set()
        self._persist_user_message_idx = 0
        self._pending_cli_user_message = None
        self._parent_session_id = None


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = open_persistence(profile_scope(home=tmp_path), eager=True)
    seed_session(db, "test", "cli", model="m")
    try:
        yield Agent(db, "test")
    finally:
        db.close()


@pytest.mark.parametrize('supplied', ['none','user','assistant','both'])
@pytest.mark.parametrize('edit',['untagged','tagged'])
def test_ack(live,monkeypatch,supplied,edit):
    db = live.persistence
    pair = [dict(role='user', content='Q'),dict(role='assistant',content='A')]
    for i,m in enumerate(pair):
        if supplied in ('both',m['role']):
            m['message_uid']=str(i+1)*32
    if edit=='tagged':
        from agent.message_metadata import tag_turn_row
        live._current_turn_token='current'
        for m in pair:
            tag_turn_row(m, 'current')
    cls = type(db.messages)
    original = cls.append_batch
    def lost(self,*args,**kwargs):
        original(self,*args,**kwargs)
        raise RuntimeError('ack lost')
    with monkeypatch.context() as m:
        m.setattr(cls,'append_batch',lost)
        assert not live._flush_messages_to_session_db(pair)
    assert len(transcript_rows(db,'test'))==2
    assert live._flush_messages_to_session_db(pair)
    assert [m['content'] for m in transcript_rows(db,'test')]==[m['content'] for m in pair]


def test_fresh_turn_with_new_supplied_uids_is_not_taken_for_a_retry(live):
    """A fresh exchange whose caller-supplied uids were never part of an attempted write still inserts;
    the retry evidence is the attempted batch, not the presence of an external uid (#181019)."""
    db = live.persistence
    assert live._flush_messages_to_session_db([dict(role='user', content='Q'), dict(role='assistant', content='A')])
    fresh = [dict(role='user', content='Q', message_uid='a' * 32),
             dict(role='assistant', content='A', message_uid='b' * 32)]
    assert live._flush_messages_to_session_db(fresh)
    assert [m['content'] for m in transcript_rows(db, 'test')] == ['Q', 'A', 'Q', 'A']
