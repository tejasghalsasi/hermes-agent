"""Idle state-meta probes seek the key index without changing LIKE or stored-order semantics."""

import itertools
import random
import sqlite3

import pytest

from persistence.sqlite._state.common import (
    escape_like as _escape_like, key_prefix_ranges_casefold,
)
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_holder import raw_holder


@pytest.mark.parametrize("prefix", ["heartbeat:", "loop:"])
def test_idle_prefix_probe_seeks_key_index(tmp_path, monkeypatch, prefix):
    with open_persistence(profile_scope(home=tmp_path)) as store:
        store.state_meta.set(prefix + "z", "1")
        holder = raw_holder(store)
        read_all = holder._read_all
        captured = []

        def capture(sql, params=()):
            captured.append((sql, params))
            return read_all(sql, params)

        monkeypatch.setattr(holder, "_read_all", capture)
        assert holder.list_meta_prefix(prefix) == [(prefix + "z", "1")]
        (sql, params), = captured
        with holder._read_ctx() as conn:
            plan = "\n".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params))
        assert "SEARCH state_meta USING INDEX" in plan
        assert "SCAN state_meta" not in plan


# The characters the range builder treats specially (NUL ends LIKE's C string, its UTF-8 reader folds
# U+FFFE/U+FFFF to U+FFFD, U+10FFFF has no successor, U+D800 is skipped), with case pairs and LIKE metachars.
_EDGE_ALPHABET = ("a", "A", "b", ":", "_", "%", "\\", "\0", "\ud7ff", "\ue000",
                  "\ufffd", "\ufffe", "\uffff", "\U0010ffff")


def test_prefix_seek_returns_exactly_what_the_escaped_like_scan_did(tmp_path):
    keys = ["".join(chars) for size in (1, 2, 3) for chars in itertools.product(_EDGE_ALPHABET, repeat=size)]
    random.Random(173022).shuffle(keys)  # stored order differs from key order
    prefixes = ["".join(chars) for size in (1, 2) for chars in itertools.product(_EDGE_ALPHABET, repeat=size)]
    with open_persistence(profile_scope(home=tmp_path)) as store:
        holder = raw_holder(store)
        holder._execute_write(lambda conn: conn.executemany(
            "INSERT INTO state_meta(key, value) VALUES (?, ?)", [(key, str(i)) for i, key in enumerate(keys)]))

        def like_scan(prefix):  # the query list_meta_prefix ran before the seek
            rows = holder._read_all("SELECT key, value FROM state_meta WHERE key LIKE ? ESCAPE '\\'",
                                    (_escape_like(prefix) + "%",))
            return [(row[0], row[1]) for row in rows]

        assert holder.list_meta_prefix("") == []
        mismatched = [p for p in prefixes if holder.list_meta_prefix(p) != like_scan(p)]
        assert mismatched == []
        assert len(holder.list_meta_prefix("a")) > 100  # many rows, several leading variants


_GATEWAY_FAMILIES = (
    "gateway.admission.result.v1.",
    "gateway.terminal_identity.v1.",
    "gateway.terminal_admission.v1.",
    "gateway.local_policy.v1:",
)


def _gateway_prompt_keys():
    prefix = "gateway.prompts.v1."
    exact = [prefix + f"session-{i}" for i in range(20)]
    mixed = ["Gateway.prompts.v1.session-x", "gAteway.Prompts.v1.session-y", "GATEWAY.PROMPTS.V1.session-z"]
    return prefix, exact, mixed


def test_gateway_prompts_prefix_ranges_cover_only_prompt_rows_in_memory():
    prefix, exact, mixed = _gateway_prompt_keys()
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT)")
    family_keys = [f"{family}{i:032x}" for family in _GATEWAY_FAMILIES for i in range(250)]
    conn.executemany(
        "INSERT INTO state_meta(key, value) VALUES (?, ?)",
        [(key, "x" * 40) for key in family_keys + exact + mixed],
    )

    ranges = key_prefix_ranges_casefold(prefix)
    assert (prefix, prefix[:-1] + "/") in ranges
    assert ("gate", "gatf") not in ranges
    assert len(ranges) <= 16

    bound_sql = " OR ".join("(key >= ? AND key < ?)" for _ in ranges)
    bound_params = tuple(bound for pair in ranges for bound in pair)
    inside = {row[0] for row in conn.execute("SELECT key FROM state_meta WHERE " + bound_sql, bound_params)}
    assert inside == set(exact + mixed)

    matched = [
        row[0] for row in conn.execute(
            f"SELECT key FROM state_meta WHERE key LIKE ? ESCAPE '\\' AND ({bound_sql})",
            (_escape_like(prefix) + "%", *bound_params),
        )
    ]
    assert sorted(matched) == sorted(exact + mixed)


def test_gateway_prompts_list_meta_prefix_reads_only_its_rows(tmp_path, monkeypatch):
    prefix, exact, mixed = _gateway_prompt_keys()
    family_keys = [f"{family}{i:032x}" for family in _GATEWAY_FAMILIES for i in range(60)]
    stored = family_keys + exact + mixed
    values = {key: str(index) for index, key in enumerate(stored)}

    with open_persistence(profile_scope(home=tmp_path)) as store:
        holder = raw_holder(store)
        holder._execute_write(lambda conn: conn.executemany(
            "INSERT INTO state_meta(key, value) VALUES (?, ?)", [(key, values[key]) for key in stored]))
        actual_read_all = holder._read_all
        captured = []

        def capture(sql, params=()):
            captured.append((sql, params))
            return actual_read_all(sql, params)

        monkeypatch.setattr(holder, "_read_all", capture)
        assert holder.list_meta_prefix(prefix) == [(key, values[key]) for key in exact + mixed]
        (sql, params), = captured

        assert params[0] == _escape_like(prefix) + "%"
        bounds = params[1:]
        ranges = list(zip(bounds[0::2], bounds[1::2]))
        assert (prefix, prefix[:-1] + "/") in ranges
        assert ("gate", "gatf") not in ranges
        assert len(ranges) <= 16

        bound_sql = " OR ".join("(key >= ? AND key < ?)" for _ in ranges)
        bound_params = tuple(bound for pair in ranges for bound in pair)
        with holder._read_ctx() as conn:
            plan = "\n".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params))
            assert "SEARCH state_meta USING INDEX" in plan
            assert "SCAN state_meta" not in plan
            inside = {
                row[0] for row in conn.execute("SELECT key FROM state_meta WHERE " + bound_sql, bound_params)
            }
        assert inside == set(exact + mixed)
