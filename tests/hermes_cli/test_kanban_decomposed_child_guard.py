"""#172820: a re-promoted decomposed root must not create duplicate children by title."""
from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli.kanban_db_graph import decompose_triage_task


@pytest.fixture
def board(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _decomposed_root(conn):
    specs = [
        {"title": "Research implementation options", "body": "Survey approaches", "assignee": "researcher"},
        {"title": "Implement selected fix", "body": "Build it", "assignee": "engineer"},
    ]
    root = kb.create_task(conn, title="Epic", body="Create these exact children.", assignee="orch", triage=True)
    child_ids = decompose_triage_task(conn, root, root_assignee="orch", children=specs, author="decomposer")
    for cid in child_ids:
        kb.complete_task(conn, cid, result="delivered")
    for _ in range(50):
        if not kb.claim_task(conn, root, ttl_seconds=300):
            break
        kb.reclaim_task(conn, root, reason="re-promote")
    return root, child_ids, specs


def test_repromoted_root_refuses_exact_normalized_child_title(board):
    with kbc.connect_closing() as conn:
        root, child_ids, _specs = _decomposed_root(conn)
        assert kb.get_task(conn, root).status in {"ready", "running"}
        before = conn.execute("SELECT count(*) FROM tasks").fetchone()[0]
        with pytest.raises(ValueError, match=child_ids[0]):
            kb.create_task(conn, title="  research   IMPLEMENTATION\toptions ", body="dup",
                           assignee="researcher", creator_task_id=root)
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == before

        # Similar but not exact title is still allowed for the same root.
        new_id = kb.create_task(conn, title="Research implementation options v2", body="new",
                                assignee="researcher", creator_task_id=root)
        assert kb.get_task(conn, new_id)

        # Another root may legitimately reuse the same title.
        other = kb.create_task(conn, title="Other epic", assignee="orch", triage=True)
        other_child = kb.create_task(conn, title="Research implementation options", assignee="researcher",
                                     creator_task_id=other)
        assert kb.get_task(conn, other_child)


def test_creator_without_decomposed_event_is_unchanged(board):
    with kbc.connect_closing() as conn:
        root = kb.create_task(conn, title="Plain card", assignee="orch")
        first = kb.create_task(conn, title="Same title child", assignee="researcher", creator_task_id=root)
        second = kb.create_task(conn, title="same  title child", assignee="researcher", creator_task_id=root)
        assert first != second
