"""#168135: auto-decompose must keep a worker card's assignee (and record any real ownership change)."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_decompose as decomp
from hermes_cli.kanban_db_graph import decompose_triage_task


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _profiles(names):
    from types import SimpleNamespace
    fake = [SimpleNamespace(name=n, is_default=(i == 0), description=f"desc {n}", description_auto=False,
                            model="m", provider="p", skill_count=1) for i, n in enumerate(names)]
    return [patch("hermes_cli.profiles.list_profiles", return_value=fake),
            patch("hermes_cli.profiles.profile_exists", side_effect=lambda x: x in names),
            patch("hermes_cli.profiles.get_active_profile_name", return_value=names[0])]


def _reply():
    resp = MagicMock()
    resp.choices = [MagicMock()]
    resp.choices[0].message.content = json.dumps({
        "fanout": True,
        "tasks": [{"title": "leg one", "body": "do it", "assignee": "ops-worker"}],
    })
    return resp


def test_direct_decompose_preserves_worker_root_and_does_not_invent_an_assignee(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Reconcile main", assignee="ops-worker", triage=True)
        child_ids = decompose_triage_task(
            conn, tid, root_assignee="orchestrator",
            children=[{"title": "leg", "assignee": "ops-worker"}], author="auto-decomposer")
        root = kb.get_task(conn, tid)
        events = kb.list_events(conn, tid)
    assert child_ids
    assert root.assignee == "ops-worker", "worker-owned card was rebound to the lead profile"
    decomposed = [e for e in events if e.kind == "decomposed"]
    assert decomposed and decomposed[-1].payload.get("root_assignee") == "ops-worker"
    assert not [e for e in events if e.kind == "assigned"], "no ownership change happened"


def test_unassigned_root_flip_to_orchestrator_emits_assigned_event(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Fresh idea", triage=True)
        decompose_triage_task(conn, tid, root_assignee="orchestrator",
                              children=[{"title": "leg", "assignee": "ops-worker"}], author="auto-decomposer")
        root = kb.get_task(conn, tid)
        events = kb.list_events(conn, tid)
    assert root.assignee == "orchestrator"
    assigned = [e for e in events if e.kind == "assigned"]
    assert assigned and assigned[-1].payload == {"assignee": "orchestrator", "from": None}


def test_configured_orchestrator_does_not_override_worker_in_decompose_task(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="Reconcile main", assignee="ops-worker", triage=True)
    patches = _profiles(["orchestrator", "ops-worker"])
    for p in patches:
        p.start()
    try:
        with patch("agent.auxiliary_client.call_llm", return_value=_reply()), patch(
            "hermes_cli.config.load_config_readonly",
            return_value={"kanban": {"orchestrator_profile": "orchestrator", "auto_decompose": True}},
        ):
            outcome = decomp.decompose_task(tid, author="auto-decomposer")
    finally:
        for p in patches:
            p.stop()
    assert outcome.ok, outcome.reason
    with kbc.connect() as conn:
        root = kb.get_task(conn, tid)
    assert root.assignee == "ops-worker"
