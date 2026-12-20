#!/usr/bin/env python3
"""Bridge desktop-only tools to Hermes-desktop renderer events.

The desktop ``tui_gateway`` installs an emitter via :func:`set_emitter`; elsewhere it
stays ``None`` and tools report "desktop only". Routing keys off ``HERMES_UI_SESSION_ID``
so the event lands on the window that owns the turn (the sink is lock-guarded).

Window-level events (``pane.reveal``, ``preview.open``) route by
``HERMES_UI_SESSION_ID`` — the window/socket that owns the turn.
Session-scoped events (``message.reaction``) route by ``HERMES_SESSION_ID``
so the renderer's gateway-event stream, keyed on the chat session, receives
the frame on the correct transcript transport (#80678).
A hosted group-room member turn has no desktop window even when its hidden
local session carries an id: window events must fail instead of reporting
success for an event no window will show (#172695).
"""

import json
from typing import Callable, FrozenSet, Optional

from gateway.session_context import get_session_env
from tools.registry import tool_error

# (sid, event, payload) sink, installed by the desktop gateway.
_emit: Optional[Callable[[str, str, dict], None]] = None

# True when the installed emitter resolves the window from HERMES_SESSION_ID
# itself (the session authority's local-viewer sink does) and may receive an
# empty HERMES_UI_SESSION_ID.
_emitter_routes_by_session: bool = False

# Events that target a specific chat session rather than a window/socket.
# The renderer's gateway-event stream is keyed on the session id, so
# routing these through HERMES_UI_SESSION_ID (the window identity) means
# the frame lands on a stream that doesn't own the transcript and is
# never painted (#80678).
_SESSION_SCOPED_EVENTS: frozenset[str] = frozenset({"message.reaction"})


def set_emitter(fn: Optional[Callable[[str, str, dict], None]], *, routes_by_session: bool = False) -> None:
    """Install (or clear) the renderer-event sink. Called by the desktop gateway.

    ``routes_by_session`` marks a sink that falls back to ``HERMES_SESSION_ID`` itself
    (the authority's local-viewer emitter), so an empty ``HERMES_UI_SESSION_ID`` is not
    an error on that path."""
    global _emit, _emitter_routes_by_session
    _emit = fn
    _emitter_routes_by_session = bool(fn is not None and routes_by_session)


def is_group_room_member_turn() -> bool:
    """True inside a hosted group-chat member turn (a hidden ``bot_room`` session).

    Such a turn runs locally but has no desktop window; window events must not be
    published to its own hidden session stream and reported as delivered (#172695)."""
    for name in ("HERMES_SESSION_SOURCE", "HERMES_SESSION_PLATFORM"):
        if str(get_session_env(name, "") or "").strip() == "bot_room":
            return True
    try:
        from gateway.session_policy import active_policy
        if getattr(active_policy(), "source", None) == "bot_room":
            return True
    except Exception:
        pass
    try:
        from gateway.hosted_room_execution_policy import current_room_execution_policy
        if current_room_execution_policy() is not None:
            return True
    except Exception:
        pass
    return False


def user_enabled(setting: str, default: bool) -> bool:
    """Read a desktop Appearance switch from ``display.<setting>``. The renderer mirrors
    these toggles onto the CONNECTED gateway's config, so this is the user's real answer
    for local/SSH/URL/cloud gateways alike; ``check_fn``s use it to withdraw a tool from
    the schema. Unreadable config -> ``default`` so a shipped-on feature does not vanish
    on a transient read error."""
    try:
        from hermes_cli.config import load_config_readonly
        display = load_config_readonly().get("display")
    except Exception:
        return default
    if not isinstance(display, dict) or setting not in display:
        return default
    return bool(display.get(setting))


def emit(event: str, payload: dict) -> bool:
    """Route ``event`` to the window owning the current turn; False when no emitter or
    no window/session id can receive it."""
    if _emit is None or is_group_room_member_turn():
        return False
    if event in _SESSION_SCOPED_EVENTS:
        sid = get_session_env("HERMES_SESSION_ID", "")
        if not sid:
            sid = get_session_env("HERMES_UI_SESSION_ID", "")
    else:
        sid = get_session_env("HERMES_UI_SESSION_ID", "")
        if not sid and _emitter_routes_by_session:
            # Session-authority local-viewer turns bind only HERMES_SESSION_ID;
            # their emitter resolves the turn from it.
            sid = get_session_env("HERMES_SESSION_ID", "")
    if not sid:
        # A turn with no window/session id cannot have a window to route to;
        # report failure instead of a phantom emit (#172695).
        return False
    _emit(sid, event, payload)
    return True


def emit_or_error(event: str, payload: dict, fail_prefix: str, desktop_only: str, result: dict) -> str:
    """Emit ``event``; ``tool_error`` text on failure (``fail_prefix`` + exception, or
    ``desktop_only`` when no emitter), else ``result`` as JSON. Calls ``emit`` via the
    module attribute so tests can patch it."""
    try:
        ok = emit(event, payload)
    except Exception as exc:
        return tool_error(f"{fail_prefix}{exc}")
    return json.dumps(result, ensure_ascii=False) if ok else tool_error(desktop_only)


def passthrough_json(raw) -> str:
    """Desktop answers with a JSON object; pass it through, else wrap the raw text."""
    try:
        return json.dumps(json.loads(raw), ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps({"text": str(raw)}, ensure_ascii=False)
