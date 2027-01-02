"""#167938: a brand-new route (webhook delivery/cron tick) must use the per-key UPSERT, not the full routing rewrite."""
from __future__ import annotations

import json

from gateway.config import GatewayConfig, Platform
from gateway.session import SessionSource, SessionStore


def _make_store(tmp_path, monkeypatch):
    import hermes_constants

    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: tmp_path)
    return SessionStore(sessions_dir=tmp_path / "sessions", config=GatewayConfig())


def test_new_route_uses_single_key_upsert_and_skips_full_index_rewrite(tmp_path, monkeypatch):
    store = _make_store(tmp_path, monkeypatch)
    routing_cls = type(store.persistence.routing)
    upserts, replaces = [], []
    real_upsert = routing_cls.upsert_routing_entry
    real_replace = routing_cls.replace_routing_entries

    def count_upsert(self, session_key, entry_json, *, routing_scope=""):
        upserts.append(session_key)
        return real_upsert(self, session_key, entry_json, routing_scope=routing_scope)

    def count_replace(self, entries, *, routing_scope=""):
        replaces.append(len(entries))
        return real_replace(self, entries, routing_scope=routing_scope)

    monkeypatch.setattr(routing_cls, "upsert_routing_entry", count_upsert)
    monkeypatch.setattr(routing_cls, "replace_routing_entries", count_replace)
    source = SessionSource(platform=Platform.WEBHOOK, chat_id="route:ticket-1", chat_type="dm", user_id="wh-1")

    entry = store.get_or_create_session(source)

    assert entry.session_key
    assert upserts == [entry.session_key], "new route must upsert its single route row"
    assert replaces == [], "new route must not rewrite every routing row"
    rows = store.persistence.routing.load_routing_entries(routing_scope=store._routing_scope())
    assert json.loads(rows[entry.session_key])["session_id"] == entry.session_id
    assert not (tmp_path / "sessions" / "sessions.json").exists(), "fast path leaves the legacy mirror alone"
    store.close_all_db_handles()
