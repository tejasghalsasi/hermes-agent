"""A compression rotation must not steal the canonical hidden bot_room session's title.

RoomLink admission (`gateway.session_api.restore_api_session`) requires the canonical hidden
``bot_room`` root to keep ``title = 'Group: <room_id>'``. Compression carries the parent title to
the child through the title-uniqueness resolver, which clears a hidden compression ancestor's title;
for a room root that clears the identity check and every later dispatch fails ``admission_conflict``.
"""
from types import SimpleNamespace

from agent.conversation_compression import _carry_session_state_to_child
from tests.fixtures.storage_seed import seed_session
from tests.gateway.fixtures.storage_handles import close_storage_handles, storage_handle


def _agent(db, session_id):
    return SimpleNamespace(persistence=db, _session_db=db, session_id=session_id, platform='api_server')


def test_compression_does_not_move_hidden_bot_room_title_to_child(tmp_path):
    db = storage_handle(tmp_path)
    root = 'room_8a0cf766ee974d0d05b672da4e3242ef'
    child = '20261220_140345_3d000e'
    seed_session(db, root, 'bot_room', title='Group: f5f1d2d4-42cc-4bd4-a25a-651c878fb3d0',
                 hidden=True, end_reason='compression')
    seed_session(db, child, 'api_server', parent_session_id=root)

    _carry_session_state_to_child(_agent(db, child), root, 'Group: f5f1d2d4-42cc-4bd4-a25a-651c878fb3d0')

    root_row = db.sessions.get(root)
    assert root_row.title == 'Group: f5f1d2d4-42cc-4bd4-a25a-651c878fb3d0'
    assert root_row.hidden is True
    assert db.sessions.get(child).title is None


def test_ordinary_compression_still_moves_title_to_child(tmp_path):
    db = storage_handle(tmp_path)
    seed_session(db, 'parent', 'cli', title='My conversation', end_reason='compression')
    seed_session(db, 'child', 'cli', parent_session_id='parent')

    _carry_session_state_to_child(_agent(db, 'child'), 'parent', 'My conversation')

    assert db.sessions.get('child').title == 'My conversation'
    assert db.sessions.get('parent').title is None
