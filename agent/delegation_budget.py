"""Shared token budget for one ``delegate_task`` batch.

Sibling children of one delegate_task call each track their own
``agent.session_total_tokens``, so a batch has no aggregate view of what it has
spent. This module keeps a small ledger per batch under
``<hermes_home>/delegation-boards/<batch>.budget.json`` and answers the two
questions the turn loop needs: how many tokens has the batch spent, and is it
past the configured ``delegation.token_budget``.

The ledger only counts. Enforcement (refusing the next model call) lives at the
model-call gate and reads :func:`delegation_budget_exhausted`.
"""

from __future__ import annotations

import json
import math
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:  # POSIX advisory locks; Windows falls back to the in-process lock only.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

from hermes_constants import get_hermes_home

_THREAD_LOCK = threading.Lock()
STATE_OK = "ok"
STATE_WARN = "warn"
STATE_EXHAUSTED = "exhausted"


def _sanitize_batch_id(batch_id: Any) -> str:
    raw = str(batch_id or "").strip()
    clean = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in raw)
    if not clean or clean in (".", ".."):
        raise ValueError("delegation budget batch id is required")
    return clean


def budget_path(batch_id: Any) -> Path:
    """Ledger path for ``batch_id``: ``<hermes_home>/delegation-boards/<batch>.budget.json``."""
    return get_hermes_home() / "delegation-boards" / f"{_sanitize_batch_id(batch_id)}.budget.json"


def resolve_token_budget(raw: Any) -> int:
    """Positive int token cap, or 0 when off. Rejects bools and junk strings."""
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return max(0, raw)
    if isinstance(raw, float):
        return int(raw) if math.isfinite(raw) and raw > 0 else 0
    if isinstance(raw, str):
        text = raw.strip().replace("_", "")
        return int(text) if text.isdigit() and int(text) > 0 else 0
    return 0


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Serialize read-modify-write access to one ledger file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _THREAD_LOCK:
        handle = open(path.with_suffix(".lock"), "a+", encoding="utf-8-sig")
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()


def _read(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.replace(tmp, path)


def tokens_used(batch_id: Any) -> int:
    """Tokens recorded for ``batch_id`` so far; 0 for a missing or corrupt ledger."""
    raw = _read(budget_path(batch_id)).get("tokens", 0)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0


def record_tokens(batch_id: Any, tokens: Any) -> int:
    """Add ``tokens`` to the batch ledger and return the new total.

    Non-positive and non-numeric counts are ignored (the ledger never moves
    backwards); parallel children in one process serialize on the file lock so
    no child's add is lost.
    """
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens <= 0:
        return tokens_used(batch_id)
    path = budget_path(batch_id)
    with _locked(path):
        data = _read(path)
        current = data.get("tokens", 0)
        total = (current if isinstance(current, int) and not isinstance(current, bool) and current > 0 else 0) + tokens
        calls = data.get("calls", 0)
        data["tokens"] = total
        data["calls"] = (calls if isinstance(calls, int) and not isinstance(calls, bool) else 0) + 1
        _write(path, data)
    return total


def token_budget_state(batch_id: Any, budget: Any, warn_ratio: Any = None) -> str:
    """``ok`` under the warn threshold, ``warn`` from it up to the cap, ``exhausted`` at or past it.

    ``budget`` of 0 (or junk) disables the feature and always reads ``ok``.
    """
    cap = resolve_token_budget(budget)
    if cap <= 0:
        return STATE_OK
    used = tokens_used(batch_id)
    if used >= cap:
        return STATE_EXHAUSTED
    from agent.iteration_budget import normalize_budget_warning_ratio

    ratio = normalize_budget_warning_ratio(warn_ratio)
    if ratio is not None and used >= ratio * cap:
        return STATE_WARN
    return STATE_OK


def delegation_budget_exhausted(agent: Any) -> bool:
    """True when the running child's batch has spent its ``delegation.token_budget``.

    Off unless the agent carries a positive ``_delegation_token_budget`` AND belongs
    to a delegation batch (``_delegation_id``); the parent is never gated.
    """
    cap = resolve_token_budget(getattr(agent, "_delegation_token_budget", 0))
    batch = getattr(agent, "_delegation_id", None)
    if cap <= 0 or not batch:
        return False
    return tokens_used(batch) >= cap


def budget_warning_due(agent: Any, warn_ratio: Any = None) -> bool:
    """True once per agent when the batch crosses the warn ratio; latches
    ``_delegation_budget_warned`` so the notice is not repeated every iteration."""
    cap = resolve_token_budget(getattr(agent, "_delegation_token_budget", 0))
    batch = getattr(agent, "_delegation_id", None)
    if cap <= 0 or not batch or getattr(agent, "_delegation_budget_warned", False):
        return False
    if token_budget_state(batch, cap, warn_ratio) not in (STATE_WARN, STATE_EXHAUSTED):
        return False
    agent._delegation_budget_warned = True
    return True


__all__ = [
    "STATE_EXHAUSTED",
    "STATE_OK",
    "STATE_WARN",
    "budget_path",
    "budget_warning_due",
    "delegation_budget_exhausted",
    "record_tokens",
    "resolve_token_budget",
    "token_budget_state",
    "tokens_used",
]
