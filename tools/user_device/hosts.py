"""Execution hosts the model can switch between with ``change_host``.

A host is one of ``agent`` (the machine the agent itself runs on), ``user`` (the user's computer
connected through Hermes Desktop) or a saved SSH machine enabled for the agent — the same ids the
tools' ``device`` parameter offers. Switching does not change a tool's schema or name: later
``terminal``/``read_file``/``write_file``/``patch``/``search_files`` calls that omit ``device`` run
on the active host instead of the agent machine. The host definitions themselves stay in the
shared gateway-connections registry (``hermes machines``), which the model never edits.

The profile default (``hermes machines use``) and per-session switches are persisted in
``<HERMES_HOME>/active-hosts.json`` so a restarted process reads the same choice:

    {"version": 1, "default": "<host id>" | null, "sessions": {"<session>": {"host": "<id>", "updated_at": <epoch>}}}

``default`` null means ``agent``. A session override (including an explicit ``agent``) wins over
the profile default; an absent override falls back to the default, then to ``agent``.
"""
from __future__ import annotations

import copy
import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

from hermes_constants import get_hermes_home
from tools.user_device.descriptor import agent_host_summary
from tools.user_device.machines import list_agent_machines, machine_target
from utils import atomic_json_write, read_json_or_empty

logger = logging.getLogger(__name__)

AGENT_HOST = "agent"
USER_HOST = "user"
STATE_NAME = "active-hosts.json"
STATE_VERSION = 1
_SESSION_TTL_S = 30 * 24 * 3600
_MAX_SESSIONS = 200

_lock = threading.RLock()
_cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}


class HostError(ValueError):
    """A host switch that names no available host."""


def state_path() -> Path:
    """The profile's active-host state file."""
    return get_hermes_home() / STATE_NAME


def _clean_host(value: Any) -> Optional[str]:
    text = str(value).strip() if value is not None else ""
    return text or None


def _normalize_state(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    sessions_raw = raw.get("sessions")
    sessions: dict[str, dict[str, Any]] = {}
    if isinstance(sessions_raw, dict):
        for key, value in sessions_raw.items():
            if not isinstance(key, str) or not key.strip():
                continue
            host = _clean_host(value.get("host")) if isinstance(value, dict) else None
            if host is None:
                continue
            updated = value.get("updated_at") if isinstance(value, dict) else None
            sessions[key.strip()] = {
                "host": host,
                "updated_at": float(updated) if isinstance(updated, (int, float)) else 0.0,
            }
    default = _clean_host(raw.get("default"))
    return {"version": STATE_VERSION, "default": None if default == AGENT_HOST else default,
            "sessions": sessions}


def _read_state() -> dict[str, Any]:
    path = state_path()
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return _normalize_state({})
    with _lock:
        cached = _cache.get(str(path))
        if cached is not None and cached[0] == stamp:
            return cached[1]
    state = _normalize_state(read_json_or_empty(path))
    with _lock:
        _cache[str(path)] = (stamp, state)
    return state


def _write_state(state: dict[str, Any]) -> None:
    path = state_path()
    doc = _normalize_state(state)
    atomic_json_write(path, doc, mode=0o600)
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = (0, 0)
    with _lock:
        _cache[str(path)] = (stamp, doc)


def session_key(session_id: Any = None, task_id: Any = None) -> str:
    """State key for a tool call: its session id, else its task id, else ``default``."""
    for value in (session_id, task_id):
        key = _clean_host(value)
        if key:
            return key
    return "default"


def _prune_sessions(sessions: dict[str, dict[str, Any]], *, now: float, keep: str) -> None:
    for key in list(sessions):
        if key != keep and now - float(sessions[key].get("updated_at") or 0.0) > _SESSION_TTL_S:
            sessions.pop(key, None)
    while len(sessions) > _MAX_SESSIONS:
        oldest = min((key for key in sessions if key != keep),
                     key=lambda key: sessions[key].get("updated_at") or 0.0, default=None)
        if oldest is None:
            break
        sessions.pop(oldest, None)


def profile_default_host() -> str:
    """The persisted default host for new sessions (``agent`` when unset)."""
    return _read_state()["default"] or AGENT_HOST


def set_profile_default_host(host: Optional[str]) -> str:
    """Persist the profile default host; empty/None/``agent`` resets it to this machine."""
    cleaned = _clean_host(host)
    with _lock:
        state = copy.deepcopy(_read_state())
        state["default"] = None if cleaned in (None, AGENT_HOST) else cleaned
        _write_state(state)
        return state["default"] or AGENT_HOST


def session_host(session_id: Any = None, task_id: Any = None) -> Optional[str]:
    """This session's explicit host override, or None when it follows the profile default."""
    entry = _read_state()["sessions"].get(session_key(session_id, task_id))
    return entry["host"] if entry else None


def set_session_host(host: str, *, session_id: Any = None, task_id: Any = None) -> str:
    """Persist *host* as the override for this session (``agent`` is stored explicitly)."""
    cleaned = _clean_host(host)
    if cleaned is None:
        raise HostError("host is required")
    key = session_key(session_id, task_id)
    now = time.time()
    with _lock:
        state = copy.deepcopy(_read_state())
        sessions = dict(state["sessions"])
        sessions[key] = {"host": cleaned, "updated_at": now}
        _prune_sessions(sessions, now=now, keep=key)
        state["sessions"] = sessions
        _write_state(state)
    return cleaned


def clear_session_host(*, session_id: Any = None, task_id: Any = None) -> None:
    """Drop this session's override so it follows the profile default again."""
    key = session_key(session_id, task_id)
    with _lock:
        state = copy.deepcopy(_read_state())
        if key in state["sessions"]:
            sessions = dict(state["sessions"])
            sessions.pop(key, None)
            state["sessions"] = sessions
            _write_state(state)


def active_host(session_id: Any = None, task_id: Any = None) -> str:
    """The host later device-capable tool calls act on: session override, profile default, agent."""
    override = session_host(session_id=session_id, task_id=task_id)
    if override:
        return override
    return profile_default_host()


def _user_route(task_id: Any = None):
    if not task_id:
        return None
    from tools.user_device.binding import route_for_task  # health: allow PLC0415 -- avoid an import cycle at module load

    return route_for_task(str(task_id))


def available_hosts(task_id: Any = None) -> list[dict[str, Any]]:
    """The hosts this session may switch to, in the order tools describe them."""
    rows: list[dict[str, Any]] = [{
        "id": AGENT_HOST, "kind": "local", "label": "This machine",
        "target": agent_host_summary(),
    }]
    route = _user_route(task_id)
    if route is not None:
        descriptor = route.descriptor or {}
        hostname = str(descriptor.get("hostname") or "").strip()
        os_name = str(descriptor.get("os_version") or descriptor.get("os") or "").strip()
        rows.append({
            "id": USER_HOST, "kind": "user",
            "label": hostname or "User's computer",
            "target": " ".join(part for part in (os_name, "via Hermes Desktop") if part),
            "withdrawn": bool(getattr(route, "withdrawn", False)),
        })
    for machine in list_agent_machines():
        rows.append({
            "id": str(machine["id"]), "kind": "ssh",
            "label": str(machine.get("label") or machine["id"]),
            "target": machine_target(machine),
        })
    return rows


def resolve_host(host: str, *, task_id: Any = None) -> str:
    """The canonical id of *host* (id or label, case-insensitive), or :class:`HostError`."""
    cleaned = _clean_host(host)
    if cleaned is None:
        raise HostError("host is required")
    wanted = cleaned.casefold()
    rows = available_hosts(task_id)
    for row in rows:
        if row["id"].casefold() == wanted or row["label"].casefold() == wanted:
            return row["id"]
    choices = ", ".join(row["id"] for row in rows) or AGENT_HOST
    if wanted == USER_HOST:
        hint = " The user's computer is available only while Hermes Desktop is connected to this chat."
    elif not any(row["kind"] == "ssh" for row in rows):
        hint = " Saved SSH machines need agent access enabled (`hermes machines allow <name>`)."
    else:
        hint = ""
    raise HostError(f"Unknown host {cleaned!r}. Available hosts: {choices}.{hint}")


def host_status(*, session_id: Any = None, task_id: Any = None) -> dict[str, Any]:
    """Current host, profile default, session override and the available host rows."""
    return {
        "current": active_host(session_id=session_id, task_id=task_id),
        "default": profile_default_host(),
        "session_override": session_host(session_id=session_id, task_id=task_id),
        "hosts": available_hosts(task_id),
    }


def change_host(host: Optional[str], *, session_id: Any = None, task_id: Any = None) -> dict[str, Any]:
    """Switch this session's host (or report status when *host* is empty)."""
    previous = active_host(session_id=session_id, task_id=task_id)
    status = host_status(session_id=session_id, task_id=task_id)
    if _clean_host(host) is None:
        return {"changed": False, **status}
    resolved = resolve_host(str(host), task_id=task_id)
    set_session_host(resolved, session_id=session_id, task_id=task_id)
    status = host_status(session_id=session_id, task_id=task_id)
    return {**status, "changed": resolved != previous, "previous": previous}
