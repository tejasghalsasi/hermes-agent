"""A corrupt task_events.payload row reads as no evidence, not a raw JSONDecodeError (#175637)."""

import json
import sqlite3

from gateway import session_kanban


def _db(tmp_path):
    path = tmp_path / "kanban.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,"
            " run_id INTEGER, kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL)")
        conn.commit()
    return path


def _insert(path, task_id, run_id, kind, payload):
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
            (task_id, run_id, kind, payload, 1))
        conn.commit()


def test_worker_result_reads_a_valid_row(tmp_path):
    path = _db(tmp_path)
    _insert(path, "t1", 7, "worker_result", json.dumps({"claim_lock": "c1", "exit_code": 0}))
    params = {"run_id": 7, "task_id": "t1", "claim_lock": "c1"}
    assert session_kanban.worker_result(str(path), params)["exit_code"] == 0


def test_worker_result_corrupt_payload_is_empty(tmp_path):
    path = _db(tmp_path)
    _insert(path, "t1", 7, "worker_result", "{bad")
    params = {"run_id": 7, "task_id": "t1", "claim_lock": "c1"}
    assert session_kanban.worker_result(str(path), params) == {}


def test_bound_worker_matches_false_for_corrupt_payload(tmp_path):
    path = _db(tmp_path)
    _insert(path, "t1", 7, "worker_bound", "{bad")
    with sqlite3.connect(path) as conn:
        assert session_kanban._bound_worker_matches(conn, {"task_id": "t1", "run_id": 7, "claim_lock": "c1"}) is False
