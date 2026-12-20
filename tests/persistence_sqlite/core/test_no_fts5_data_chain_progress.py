"""On a runtime without FTS5, data migrations must not re-run on every state.db open.

schema_version deliberately never advances there, so without separate data-chain progress the
v16 orphan arm re-tagged ordinary untitled tool-using chats written after the first open (hiding
them from session pickers), and the v20 seed added another usage row after a billing-route change.
"""

import json
import sqlite3

from persistence.sqlite import _schema
from persistence.sqlite._holder import StoreHolder
from persistence.sqlite.conversation._store.messages import append_message
from persistence.sqlite.conversation._store.sessions import create_session


def _downgrade_to_v15(holder: StoreHolder) -> None:
    holder._execute_write(lambda conn: conn.execute("UPDATE schema_version SET version = 15"))


def _fetchone(path, sql, params=()):
    raw = sqlite3.connect(str(path))
    try:
        return raw.execute(sql, params).fetchone()
    finally:
        raw.close()


def test_without_fts5_a_new_untitled_tool_chat_is_not_reclassified_on_reopen(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    holder = StoreHolder(db_path=path)
    _downgrade_to_v15(holder)
    holder.close()

    monkeypatch.setattr(_schema, "_sqlite_supports_fts5", lambda holder, cursor: False)
    StoreHolder(db_path=path).close()  # first no-FTS open runs the legacy v16 backfill

    holder = StoreHolder(db_path=path)
    create_session(holder, "chat", source="cli")
    append_message(holder, "chat", role="user", content="hello")
    append_message(holder, "chat", role="assistant", tool_calls=[
        {"id": "call-1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}])
    append_message(holder, "chat", role="tool", content="done", tool_name="terminal", tool_call_id="call-1")
    holder.close()

    StoreHolder(db_path=path).close()

    model_config = _fetchone(path, "SELECT model_config FROM sessions WHERE id = 'chat'")[0]
    assert model_config is None or "_delegate_from" not in json.loads(model_config)
    assert _fetchone(path, "SELECT version FROM schema_version")[0] == 15


def test_without_fts5_v20_usage_seed_does_not_add_a_row_after_a_billing_route_change(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    holder = StoreHolder(db_path=path)
    holder._execute_write(lambda conn: conn.execute(
        "INSERT INTO sessions (id, source, started_at, model, billing_provider, input_tokens) "
        "VALUES ('legacy', 'cli', 1.0, 'm', 'provider-a', 10)"))
    _downgrade_to_v15(holder)
    holder.close()

    monkeypatch.setattr(_schema, "_sqlite_supports_fts5", lambda holder, cursor: False)
    StoreHolder(db_path=path).close()

    holder = StoreHolder(db_path=path)
    holder._execute_write(lambda conn: conn.execute(
        "UPDATE sessions SET billing_provider = 'provider-b' WHERE id = 'legacy'"))
    holder.close()

    StoreHolder(db_path=path).close()

    assert _fetchone(
        path, "SELECT COUNT(*) FROM session_model_usage WHERE session_id = 'legacy'")[0] == 1
