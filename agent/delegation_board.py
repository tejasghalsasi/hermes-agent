"""Shared context board for one ``delegate_task`` batch.

Sibling children of the same delegate_task call only talk to the parent (and only
in their final summary). A batch that shares one JSONL board under
``<hermes_home>/delegation-boards/<batch>.jsonl`` lets every worker post findings,
read what the siblings posted, and claim a subject before working on it. Claims
expire after a TTL so a worker that died does not hold a subject forever.

Entries are numbered ``G<n>`` for the life of the board (numbers are never reused
after the oldest entries are dropped at the 1000-entry cap). Writes are guarded by
an advisory file lock so parallel children in one process do not lose each other's
entries.
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Optional

from hermes_constants import get_hermes_home

MAX_TEXT_CHARS = 500
MAX_ENTRIES = 1000
DEFAULT_CLAIM_TTL_MINUTES = 30
KINDS = ("note", "finding", "claim")

try:  # POSIX advisory locks; Windows falls back to the in-process lock only.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

_THREAD_LOCK = threading.Lock()


def _board_dir() -> Path:
    return get_hermes_home() / "delegation-boards"


def _sanitize_batch_id(batch_id: Any) -> str:
    raw = str(batch_id or "").strip()
    clean = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in raw)
    if not clean or clean in (".", ".."):
        raise ValueError("delegation board batch id is required")
    return clean


def board_path(batch_id: Any) -> Path:
    """Path of the JSONL board file for ``batch_id``."""
    return _board_dir() / f"{_sanitize_batch_id(batch_id)}.jsonl"


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _parse_ts(value: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Serialize read-modify-write access to one board file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with _THREAD_LOCK:
        handle = open(lock_path, "a+", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()


def _read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    with open(path, encoding="utf-8-sig") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # corrupt line: keep the rest of the board readable
            if isinstance(entry, dict) and isinstance(entry.get("text"), str):
                entries.append(entry)
    return entries


def _write(path: Path, entries: list[dict[str, Any]]) -> None:
    tmp = path.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.writelines(
            json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries
        )
    os.replace(tmp, path)


def _next_n(entries: list[dict[str, Any]]) -> int:
    numbers = [entry["n"] for entry in entries if isinstance(entry.get("n"), int)]
    return (max(numbers) + 1) if numbers else 1


def _normalize_text(text: Any, *, what: str = "text") -> str:
    body = str(text or "").strip()
    if not body:
        raise ValueError(f"delegate_board {what} is required")
    return body[:MAX_TEXT_CHARS]


def _normalize_author(author: Any) -> str:
    return str(author or "").strip()[:120]


def entry_label(entry: dict[str, Any]) -> str:
    """Render an entry's board id (``G<n>``)."""
    return f"G{entry.get('n', 0)}"


def _append(path: Path, entries: list[dict[str, Any]], entry: dict[str, Any]) -> None:
    entries.append(entry)
    _write(path, entries[-MAX_ENTRIES:])


def post(
    text: Any,
    *,
    batch_id: Any,
    author: Any = "",
    kind: str = "note",
) -> dict[str, Any]:
    """Append a ``note``/``finding``/``claim`` entry; identical (kind, text) returns
    the existing entry instead of a duplicate. Text is capped at 500 characters."""
    if kind not in KINDS:
        raise ValueError(f"delegate_board kind must be one of {KINDS}, got {kind!r}")
    body = _normalize_text(text)
    path = board_path(batch_id)
    with _locked(path):
        entries = _read(path)
        for entry in entries:
            if entry.get("kind") == kind and entry.get("text") == body:
                return entry
        entry = {
            "n": _next_n(entries),
            "ts": _iso(_now()),
            "author": _normalize_author(author),
            "kind": kind,
            "text": body,
        }
        _append(path, entries, entry)
        return entry


def entries(batch_id: Any, limit: int = 50) -> list[dict[str, Any]]:
    """The last ``limit`` entries on the board, oldest first (newest last)."""
    if limit <= 0:
        return []
    return _read(board_path(batch_id))[-min(int(limit), MAX_ENTRIES) :]


def search(batch_id: Any, query: Any, limit: int = 50) -> list[dict[str, Any]]:
    """Entries whose text contains every whitespace-separated ``query`` term
    (case-insensitive substring); the last ``limit`` matches, newest last."""
    terms = [term.casefold() for term in str(query or "").split() if term.strip()]
    if not terms or limit <= 0:
        return []
    matches = [
        entry
        for entry in _read(board_path(batch_id))
        if all(term in entry.get("text", "").casefold() for term in terms)
    ]
    return matches[-min(int(limit), MAX_ENTRIES) :]


def _claim_ttl(entry: dict[str, Any]) -> timedelta:
    value = entry.get("ttl_minutes", DEFAULT_CLAIM_TTL_MINUTES)
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        minutes = DEFAULT_CLAIM_TTL_MINUTES
    return timedelta(minutes=max(1, minutes))


def active_claims(
    batch_id: Any, *, now: Optional[datetime] = None
) -> list[dict[str, Any]]:
    """Claims still inside their TTL, one per (author, subject) pair (latest wins),
    as ``{"subject", "author", "expires"}`` dicts sorted by subject then author."""
    moment = now or _now()
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in _read(board_path(batch_id)):
        if entry.get("kind") != "claim":
            continue
        posted = _parse_ts(entry.get("ts"))
        if posted is None:
            continue
        expires = posted + _claim_ttl(entry)
        if expires <= moment:
            continue
        author = _normalize_author(entry.get("author"))
        subject = entry.get("text", "")
        key = (author.casefold(), subject.casefold())
        latest[key] = {
            "subject": subject,
            "author": author,
            "expires": _iso(expires),
        }
    return sorted(
        latest.values(), key=lambda item: (item["subject"].casefold(), item["author"].casefold())
    )


def claim(
    batch_id: Any,
    subject: Any,
    author: Any,
    ttl_minutes: int = DEFAULT_CLAIM_TTL_MINUTES,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Record a claim on ``subject`` by ``author`` and return ``(entry, conflicts)``
    where ``conflicts`` lists the still-active claims on the same subject held by
    other authors. Claiming again refreshes the TTL."""
    if isinstance(ttl_minutes, bool):
        raise ValueError("delegate_board ttl_minutes must be a positive integer")
    try:
        ttl = int(ttl_minutes)
    except (TypeError, ValueError) as exc:
        raise ValueError("delegate_board ttl_minutes must be a positive integer") from exc
    if ttl <= 0:
        raise ValueError("delegate_board ttl_minutes must be a positive integer")
    holder = _normalize_author(author)
    if not holder:
        raise ValueError("delegate_board claim needs an author")
    body = _normalize_text(subject, what="subject")
    path = board_path(batch_id)
    with _locked(path):
        board = _read(path)
        entry = {
            "n": _next_n(board),
            "ts": _iso(_now()),
            "author": holder,
            "kind": "claim",
            "text": body,
            "ttl_minutes": ttl,
        }
        _append(path, board, entry)
    conflicts = [
        held
        for held in active_claims(batch_id)
        if held["subject"].casefold() == body.casefold()
        and held["author"].casefold() != holder.casefold()
    ]
    return entry, conflicts


__all__ = [
    "DEFAULT_CLAIM_TTL_MINUTES",
    "KINDS",
    "MAX_ENTRIES",
    "MAX_TEXT_CHARS",
    "active_claims",
    "board_path",
    "claim",
    "entries",
    "entry_label",
    "post",
    "search",
]
