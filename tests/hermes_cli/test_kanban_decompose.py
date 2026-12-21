"""Tests for the decomposer module + `hermes kanban decompose` CLI surface.

The auxiliary LLM client is mocked — no network calls. Tests exercise the
prompt plumbing, response parsing, DB writes (via the real DB helper),
and the assignee-fallback logic.
"""

from __future__ import annotations

import json as jsonlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_decompose as decomp


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _fake_aux_response(content: str):
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = content
    return resp


def _mock_client_returning(content: str):
    client = MagicMock()
    client.chat.completions.create = MagicMock(return_value=_fake_aux_response(content))
    return client


def _patch_aux_client(content: str, *, model: str = "test-model"):
    # decompose_task now routes through call_llm (see #35566) — mock it at
    # the source module so task config, extra_body, and retries stay out of
    # unit-test scope.
    return patch(
        "agent.auxiliary_client.call_llm",
        return_value=_fake_aux_response(content),
    )


def _patch_list_profiles(names: list[str]):
    """Pretend the named profiles exist. The decomposer uses
    profiles_mod.list_profiles() to build the roster + valid-set, and
    profiles_mod.profile_exists() to resolve orchestrator/default."""
    from types import SimpleNamespace
    fake_profiles = [
        SimpleNamespace(
            name=n, is_default=(i == 0), description=f"desc for {n}",
            description_auto=False, model="m", provider="p", skill_count=1,
        )
        for i, n in enumerate(names)
    ]
    return [
        patch("hermes_cli.profiles.list_profiles", return_value=fake_profiles),
        patch("hermes_cli.profiles.profile_exists", side_effect=lambda x: x in names),
        patch("hermes_cli.profiles.get_active_profile_name", return_value=names[0] if names else "default"),
    ]


def test_decompose_with_fanout_creates_children(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="ship a feature", triage=True)

    llm_payload = jsonlib.dumps({
        "fanout": True,
        "rationale": "test split",
        "tasks": [
            {"title": "research", "body": "look it up", "assignee": "researcher", "parents": []},
            {"title": "build", "body": "code it", "assignee": "engineer", "parents": [0]},
        ],
    })

    patches = _patch_list_profiles(["orchestrator", "researcher", "engineer"])
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(llm_payload):
            outcome = decomp.decompose_task(tid, author="me")
    finally:
        for p in patches:
            p.stop()

    assert outcome.ok, outcome.reason
    assert outcome.fanout is True
    assert outcome.child_ids and len(outcome.child_ids) == 2

    with kbc.connect() as conn:
        root = kb.get_task(conn, tid)
        c0 = kb.get_task(conn, outcome.child_ids[0])
        c1 = kb.get_task(conn, outcome.child_ids[1])
    assert root.status == "todo"
    assert c0.status == "ready"
    assert c1.status == "todo"
    assert c0.assignee == "researcher"
    assert c1.assignee == "engineer"


def test_decompose_fanout_children_inherit_root_assignee_when_unrouted(kanban_home):
    """Unrouted children fall back to the ROOT task's assignee, not
    the decomposer's active profile (#114294). The active profile here is ``private``
    (an incognito profile with no credentials), so the old fallback spawned
    workers that deadlocked on capability blockers."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="ship it", assignee="zdr", triage=True)

    llm_payload = jsonlib.dumps({
        "fanout": True,
        "rationale": "test split",
        "tasks": [
            {"title": "research", "body": "look it up", "assignee": "made_up", "parents": []},
            {"title": "build", "body": "code it", "assignee": None, "parents": [0]},
        ],
    })

    # get_active_profile_name() is mocked to names[0] = "private" — the
    # global default chain would resolve there without kanban.default_assignee.
    patches = _patch_list_profiles(["private", "zdr"])
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(llm_payload), patch(
            "hermes_cli.config.load_config_readonly",
            return_value={},
        ):
            outcome = decomp.decompose_task(tid, author="me")
    finally:
        for p in patches:
            p.stop()

    assert outcome.ok, outcome.reason
    with kbc.connect() as conn:
        root = kb.get_task(conn, tid)
        c0 = kb.get_task(conn, outcome.child_ids[0])
        c1 = kb.get_task(conn, outcome.child_ids[1])
    assert c0.assignee == "zdr"
    assert c1.assignee == "zdr"
    # Same class for the root: no ``orchestrator_profile`` must not hand the
    # orchestration card to the dispatcher's own (here: incognito) profile.
    assert root.assignee == "zdr"


def test_decompose_explicit_default_assignee_wins_over_root_assignee(kanban_home):
    """An explicitly configured ``kanban.default_assignee`` stays
    authoritative for unroutable children; the root task's assignee only
    fills in when no explicit default is set (explicit config → card
    assignee → active profile)."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="ship it", assignee="engineer", triage=True)

    llm_payload = jsonlib.dumps({
        "fanout": True,
        "rationale": "test split",
        "tasks": [
            {"title": "research", "body": "look it up", "assignee": "made_up", "parents": []},
            {"title": "build", "body": "code it", "assignee": None, "parents": [0]},
        ],
    })

    patches = _patch_list_profiles(["engineer", "docs", "private"])
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(llm_payload), patch(
            "hermes_cli.config.load_config_readonly",
            return_value={"kanban": {"default_assignee": "docs"}},
        ):
            outcome = decomp.decompose_task(tid, author="me")
    finally:
        for p in patches:
            p.stop()

    assert outcome.ok, outcome.reason
    with kbc.connect() as conn:
        c0 = kb.get_task(conn, outcome.child_ids[0])
        c1 = kb.get_task(conn, outcome.child_ids[1])
    assert c0.assignee == "docs"
    assert c1.assignee == "docs"


def test_decompose_fanout_false_invalid_llm_assignee_uses_default(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="route me safely", triage=True)

    llm_payload = jsonlib.dumps({
        "fanout": False,
        "rationale": "single unit",
        "title": "Tightened title",
        "body": "Route to fallback.",
        "assignee": "made_up",
    })

    patches = _patch_list_profiles(["orchestrator", "fallback"])
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(llm_payload), patch(
            "hermes_cli.config.load_config_readonly",
            return_value={"kanban": {"default_assignee": "fallback"}},
        ):
            outcome = decomp.decompose_task(tid, author="me")
    finally:
        for p in patches:
            p.stop()

    assert outcome.ok, outcome.reason
    with kbc.connect() as conn:
        task = kb.get_task(conn, tid)
    assert task is not None
    assert task.assignee == "fallback"


def test_load_routing_falls_back_to_defaults_when_config_unreadable(kanban_home, monkeypatch):
    """decompose_task promises ok=False on expected failures; a config read that raises (missing
    profile home, HomeInitializationError) must not escape _load_routing as an exception."""
    from hermes_cli import config as config_mod

    def _boom():
        raise FileNotFoundError("profile home is gone")

    monkeypatch.setattr(config_mod, "load_config_readonly", _boom)
    routing = decomp._load_routing()
    assert routing.default_assignee == "default" and routing.auto_promote is True


def test_decompose_returns_false_when_task_not_triage(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="x")  # ready, not triage

    patches = _patch_list_profiles(["orchestrator"])
    for p in patches:
        p.start()
    try:
        outcome = decomp.decompose_task(tid, author="me")
    finally:
        for p in patches:
            p.stop()
    assert outcome.ok is False


def test_decompose_duplicate_run_is_idempotent_success(kanban_home, monkeypatch):
    """A replayed/racing duplicate `kanban decompose` on an already-decomposed
    root must return the winner's child ids with no second aux LLM call."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="ship a feature", triage=True)

    llm_payload = jsonlib.dumps({
        "fanout": True,
        "rationale": "test split",
        "tasks": [{"title": "only child", "body": "do it", "assignee": "researcher", "parents": []}],
    })
    patches = _patch_list_profiles(["orchestrator", "researcher"])
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(llm_payload):
            first = decomp.decompose_task(tid, author="me")
        assert first.ok, first.reason
        assert first.child_ids

        monkeypatch.setattr(
            decomp, "_call_aux",
            MagicMock(side_effect=AssertionError("duplicate run must not call the aux model")),
        )
        second = decomp.decompose_task(tid, author="me")
    finally:
        for p in patches:
            p.stop()

    assert second.ok is True
    assert second.fanout is True
    assert second.child_ids == first.child_ids
    assert "already decomposed" in second.reason


def test_decompose_duplicate_short_circuits_before_aux_when_re_triaged(kanban_home, monkeypatch):
    """A decomposed root that is back in triage still carries the durable
    event; a duplicate must not pay for an aux call just to hit the DB refusal."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="re-triaged root", triage=True)

    llm_payload = jsonlib.dumps({
        "fanout": True,
        "rationale": "test split",
        "tasks": [{"title": "child", "body": "do it", "assignee": "researcher", "parents": []}],
    })
    patches = _patch_list_profiles(["orchestrator", "researcher"])
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(llm_payload):
            first = decomp.decompose_task(tid, author="me")
        assert first.ok, first.reason
        with kbc.connect() as conn, kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'triage' WHERE id = ?", (tid,))
        monkeypatch.setattr(
            decomp, "_call_aux",
            MagicMock(side_effect=AssertionError("duplicate run must not call the aux model")),
        )
        second = decomp.decompose_task(tid, author="me")
    finally:
        for p in patches:
            p.stop()

    assert second.ok is True
    assert second.child_ids == first.child_ids
    assert "already decomposed" in second.reason


def test_decompose_loser_race_maps_to_winner_child_ids(kanban_home):
    """The losing decompose that reaches the write txn after a concurrent
    winner committed must return the winner's ids, not a failure."""
    from hermes_cli.kanban_db_graph import decompose_triage_task

    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="raced root", triage=True)

    winner_ids: list[str] = []

    def fake_call_llm(**_kwargs):
        # Commit the winner's graph while the loser is inside its aux call.
        with kbc.connect() as wconn:
            ids = decompose_triage_task(
                wconn, tid, root_assignee="orchestrator",
                children=[{
                    "title": "winner child", "body": "from winner",
                    "assignee": "researcher", "parents": [],
                }],
                author="winner",
            )
        assert ids
        winner_ids.extend(ids)
        return _fake_aux_response(jsonlib.dumps({
            "fanout": True,
            "rationale": "loser reply",
            "tasks": [{
                "title": "loser child", "body": "must not be created",
                "assignee": "researcher", "parents": [],
            }],
        }))

    patches = _patch_list_profiles(["orchestrator", "researcher"])
    for p in patches:
        p.start()
    try:
        with patch("agent.auxiliary_client.call_llm", side_effect=fake_call_llm), patch(
            "hermes_cli.config.load_config_readonly", return_value={},
        ):
            loser = decomp.decompose_task(tid, author="loser")
    finally:
        for p in patches:
            p.stop()

    assert winner_ids
    assert loser.ok is True, loser.reason
    assert loser.child_ids == winner_ids
    assert "already decomposed" in loser.reason
    with kbc.connect() as conn:
        root = kb.get_task(conn, tid)
        tasks = kb.list_tasks(conn)
    assert root is not None
    assert root.status == "todo"
    assert all(t.title != "loser child" for t in tasks)


def test_decomposed_child_ids_reads_latest_event(kanban_home):
    """The DB-layer helper behind the idempotent outcome: the 'decomposed'
    event carries the committed child list (fan-out + event land atomically)."""
    from hermes_cli.kanban_db_graph import decomposed_child_ids, decompose_triage_task

    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="root", triage=True)
        assert decomposed_child_ids(conn, tid) is None
        child_ids = decompose_triage_task(
            conn, tid, root_assignee="orch",
            children=[{"title": "a", "assignee": "r"}, {"title": "b", "assignee": "r"}],
            author="alice",
        )
        assert child_ids is not None
        assert decomposed_child_ids(conn, tid) == child_ids


def test_decompose_cli_duplicate_exits_zero_with_winner_child_ids(kanban_home, capsys):
    """`hermes kanban decompose <id>` replay must exit 0 with ok=true and the
    winner's child ids, not exit 1 with 'task is not in triage'."""
    from argparse import Namespace
    from hermes_cli import kanban as kanban_cli

    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="cli duplicate", triage=True)

    llm_payload = jsonlib.dumps({
        "fanout": True,
        "rationale": "test split",
        "tasks": [{"title": "only child", "body": "do it", "assignee": "researcher", "parents": []}],
    })
    patches = _patch_list_profiles(["orchestrator", "researcher"])
    for p in patches:
        p.start()
    try:
        with _patch_aux_client(llm_payload):
            first = decomp.decompose_task(tid, author="me")
        assert first.ok, first.reason
        assert first.child_ids
        with patch.object(
            decomp, "_call_aux",
            side_effect=AssertionError("duplicate run must not call the aux model"),
        ):
            rc = kanban_cli._cmd_decompose(Namespace(
                task_id=tid, all_triage=False, author="me", json=True, tenant=None,
            ))
        captured = capsys.readouterr()
    finally:
        for p in patches:
            p.stop()

    assert rc == 0
    payload = jsonlib.loads(captured.out.strip().splitlines()[-1])
    assert payload["ok"] is True
    assert payload["child_ids"] == first.child_ids
    assert "already decomposed" in payload["reason"]
    assert captured.err == ""



