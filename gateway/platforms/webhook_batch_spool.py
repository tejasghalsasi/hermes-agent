"""Durable spool for batched ``cron_job`` webhook events across a gateway restart.

A ``cron_job`` route with a ``batch`` block answers ``202 queued`` as soon as the event is in
memory. Two groups of events then lived only in memory: the batch waiting behind an active run
for the same job, and the events handed to the active run (they travel only as the run's transient
context). A gateway stop lost both, and the replay receipt on disk answered the provider's
redelivery as a duplicate for an hour.

This spool writes one record per queued event, in the gateway's own home, before the 202 is sent.
A record is marked ``in_flight`` when its batch starts and removed when the run reports a claimed
success, when the job could not be claimed (the delivery ids are released so the provider's retry
is accepted), or when the queue refuses the event. Records left behind are restored into the
batcher at the next start; a record found ``in_flight`` is restored with a marker because the
interrupted run may already have handled part of its batch.
"""
from __future__ import annotations

import json
import logging
import math
import threading
from pathlib import Path

from utils.files import atomic_json_write

SPOOL_FILENAME = "webhook_batch_spool.json"
MAX_RECORDS = 1024
STATE_QUEUED = "queued"
STATE_IN_FLIGHT = "in_flight"
_TEXT_FIELDS = ("route", "delivery_id", "event_type", "job_ref", "prompt")
_lock = threading.Lock()
logger = logging.getLogger(__name__)


class SpoolUnavailable(OSError):
    """The batch spool cannot be read, parsed or written; the delivery must be retried."""


def _key(route: str, delivery_id: str) -> str:
    return f"{len(route)}:{route}:{delivery_id}"


def _read(path: Path) -> dict[str, dict]:
    """The stored records; ``{}`` only when the spool does not exist yet."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        logger.warning("[webhook] Batch spool %s is unreadable: %s", path, exc)
        raise SpoolUnavailable(f"batch spool {path} is unreadable") from exc
    if not isinstance(data, dict):
        logger.warning("[webhook] Batch spool %s is not a JSON object", path)
        raise SpoolUnavailable(f"batch spool {path} is not a JSON object")
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)}


def _valid(record: dict) -> bool:
    if not all(isinstance(record.get(name), str) for name in _TEXT_FIELDS):
        return False
    if not isinstance(record.get("profile", ""), str):
        return False
    at = record.get("enqueued_at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(float(at)):
        return False
    return record.get("state") in (STATE_QUEUED, STATE_IN_FLIGHT)


def enqueue(home: Path, route: str, delivery_id: str, event_type: str, job_ref: str, profile: str,
            prompt: str, now: float) -> None:
    """Record the event before its 202; raises ``OSError`` when it cannot be stored.

    A record already stored for this route and delivery id is kept as it is: a retry that reached
    here must not turn an already started event back into a queued one.
    """
    path = Path(home) / SPOOL_FILENAME
    key = _key(route, delivery_id)
    with _lock:
        records = _read(path)
        if key in records:
            return
        if len(records) >= MAX_RECORDS:
            raise SpoolUnavailable(f"batch spool {path} is full ({MAX_RECORDS} records)")
        records[key] = {
            "route": route,
            "delivery_id": delivery_id,
            "event_type": event_type,
            "job_ref": job_ref,
            "profile": profile,
            "prompt": prompt,
            "enqueued_at": now,
            "state": STATE_QUEUED,
        }
        atomic_json_write(path, records, indent=None, mode=0o600)


def mark_in_flight(home: Path, entries) -> None:
    """Mark the events a started batch carries as in flight; unknown records are ignored."""
    path = Path(home) / SPOOL_FILENAME
    with _lock:
        records = _read(path)
        changed = False
        for route, delivery_id in entries:
            record = records.get(_key(route, delivery_id))
            if record is not None and record.get("state") != STATE_IN_FLIGHT:
                record["state"] = STATE_IN_FLIGHT
                changed = True
        if changed:
            atomic_json_write(path, records, indent=None, mode=0o600)


def discard(home: Path, entries) -> None:
    """Drop the records of events that are finished or given up; unknown records are ignored."""
    path = Path(home) / SPOOL_FILENAME
    with _lock:
        records = _read(path)
        dropped = [records.pop(_key(route, delivery_id), None) for route, delivery_id in entries]
        if any(record is not None for record in dropped):
            atomic_json_write(path, records, indent=None, mode=0o600)


def load(home: Path) -> list[dict]:
    """Every well-formed record, oldest first. Raises ``SpoolUnavailable`` for an unreadable spool."""
    path = Path(home) / SPOOL_FILENAME
    with _lock:
        records = _read(path)
    good: list[dict] = []
    for key, record in records.items():
        if _valid(record):
            good.append(record)
        else:
            logger.warning("[webhook] Batch spool %s has a malformed record %s; skipped", path, key)
    return sorted(good, key=lambda record: (record["enqueued_at"], record["delivery_id"], record["route"]))
