"""Regression tests for #175704 — a card parked by the block-loop breaker
(``block_loop_detected``) must stay blocked until an operator releases it.

``_has_sticky_block`` only consulted ``blocked``/``unblocked`` events, so a
card whose newest lifecycle decision was the breaker park (triage, then moved
to ``blocked``) was promoted straight back by ``recompute_ready`` on the next
tick and the same reviewer was spawned on the unchanged candidate. The park
event is now sticky; an explicit ``unblock_task`` (``unblocked`` written above
it) is still the manual release path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated HERMES_HOME with an empty kanban DB."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _park_by_breaker(conn) -> str:
    """Drive the real review-lane block -> unblock -> re-block loop until the
    breaker routes the card to ``triage`` with a ``block_loop_detected`` event."""
    tid = kb.create_task(conn, title="looping review card", assignee="worker")
    assert kb.claim_task(conn, tid, claimer="worker") is not None
    assert kb.request_review(conn, tid, summary="ready for review")
    assert kb.get_task(conn, tid).status == "review"
    assert kb.claim_review_task(conn, tid, claimer="worker") is not None
    assert kb.block_task(conn, tid, reason="no changes needed", kind="capability")
    assert kb.unblock_task(conn, tid)
    assert kb.get_task(conn, tid).status == "review"
    assert kb.claim_review_task(conn, tid, claimer="worker") is not None
    assert kb.block_task(conn, tid, reason="no changes needed", kind="capability")
    assert kb.get_task(conn, tid).status == "triage"
    assert kb.list_events(conn, tid)[-1].kind == "block_loop_detected"
    return tid


def _land_in_blocked(conn, tid: str, *, status_event: bool = False) -> None:
    """Put the parked card back in ``blocked``: a bare status write is the
    #175704 repro (block_loop_detected stays the newest event); *status_event*
    adds the dashboard drag-drop ``status`` row (``_set_status_direct``)."""
    with kb.write_txn(conn):
        conn.execute("UPDATE tasks SET status='blocked' WHERE id=?", (tid,))
        if status_event:
            kb._append_event(
                conn, tid, "status",
                {"status": "blocked", "requested_status": "blocked"},
            )


@pytest.mark.parametrize("status_event", [False, True])
def test_loop_parked_card_in_blocked_is_not_promoted(kanban_home: Path, status_event: bool) -> None:
    """A card in ``blocked`` whose newest lifecycle decision is the breaker park
    must survive ``recompute_ready`` (before the fix it is promoted back)."""
    with kbc.connect_closing() as conn:
        tid = _park_by_breaker(conn)
        _land_in_blocked(conn, tid, status_event=status_event)
        for _ in range(5):
            assert kb.recompute_ready(conn) == 0
            assert kb.get_task(conn, tid).status == "blocked"


def test_unblock_still_releases_a_loop_parked_card(kanban_home: Path) -> None:
    """The manual release path stays open: ``unblock_task`` writes ``unblocked``
    above the park event and the card resumes its review phase."""
    with kbc.connect_closing() as conn:
        tid = _park_by_breaker(conn)
        _land_in_blocked(conn, tid)
        assert kb.unblock_task(conn, tid)
        assert kb.get_task(conn, tid).status == "review"
        assert kb.recompute_ready(conn) == 0
        assert kb.get_task(conn, tid).status == "review"
