"""Read-only event-level trace of one session from the existing session store.

``hermes sessions trace <session_id>`` prints an ordered, machine-readable timeline of what
happened in a conversation: human and assistant turns, tool calls and results, ``delegate_task``
subagent spawns, compression (an in-place summary row or a compression-continuation boundary),
and errors. Every event is derived from rows the session store already holds; the trace writes
nothing and creates no new persistence.

The default CLI output is JSON Lines: a ``type: "session"`` header line (session metadata, its
compression segments, its delegate child sessions, and event counts) followed by one event per
line. ``--json`` prints the whole ``{"version", "session", "delegates", "events",
"event_counts"}`` document instead.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any, Iterable, Iterator, Mapping, Optional

from persistence.conversation.messages import TranscriptRead, TranscriptView
from persistence.conversation.sessions import ERROR_FINISH_REASONS
from persistence.core.conventions import RowVisibility

TRACE_VERSION = 1
DEFAULT_PREVIEW_CHARS = 200

#: Event types this trace emits, in the order they can first appear.
EVENT_TYPES = ("turn", "tool_call", "tool_result", "subagent_spawn", "compression", "error")


def _text_preview(text: str, limit: int) -> str:
    """Single-line whitespace-collapsed preview truncated to *limit* characters."""
    flat = " ".join(str(text).split())
    if len(flat) <= limit:
        return flat
    if limit <= 1:
        return flat[:limit]
    return flat[: limit - 1].rstrip() + "…"


def _content_text(content: Any) -> str:
    """Visible text of a stored message content value, JSON-fallback for structured values."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        from session_rules.turns import flatten_message_text

        text = flatten_message_text(content)
        if text:
            return text
    if isinstance(content, (Mapping, list)):
        try:
            return json.dumps(content, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            return str(content)
    return str(content)


def _parsed_json(content: Any) -> Any:
    """Decoded JSON for a JSON-text tool result (or a mapping/list already decoded), else None."""
    if isinstance(content, str):
        stripped = content.strip()
        if stripped[:1] in ("{", "["):
            try:
                return json.loads(stripped)
            except (TypeError, ValueError):
                return None
        return None
    return content if isinstance(content, (Mapping, list)) else None


def _tool_result_text(content: Any) -> str:
    """Readable output of a tool result row, preferring its output/error field over raw JSON."""
    payload = _parsed_json(content)
    if isinstance(payload, Mapping):
        for key in ("output", "stdout", "content", "result"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value
            if isinstance(value, (Mapping, list)):
                try:
                    return json.dumps(value, ensure_ascii=False, sort_keys=True)
                except (TypeError, ValueError):
                    pass
        for key in ("error", "message", "stderr"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value
        try:
            return json.dumps(payload, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            pass
    return _content_text(content)


def _tool_result_error(content: Any) -> Optional[str]:
    """Error text carried by a tool result envelope, or None when the result is not an error."""
    payload = _parsed_json(content)
    if not isinstance(payload, Mapping):
        return None
    error = payload.get("error")
    if isinstance(error, str) and error.strip():
        return _text_preview(error, 300)
    if payload.get("is_error") is True or payload.get("success") is False or payload.get("status") in ("error", "failed"):
        detail = payload.get("message") or payload.get("status") or "tool reported failure"
        return _text_preview(str(detail), 300)
    exit_code = payload.get("exit_code")
    if isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
        return f"exit_code={exit_code}"
    return None


def _tool_calls(row: Any) -> Iterator[tuple[str, Optional[str], str, Any]]:
    """Yield ``(name, call_id, raw_arguments_text, parsed_arguments)`` for one assistant row."""
    calls = getattr(row, "tool_calls", None)
    if not isinstance(calls, (list, tuple)):
        return
    for tc in calls:
        if not isinstance(tc, Mapping):
            continue
        fn = tc.get("function")
        fn = fn if isinstance(fn, Mapping) else {}
        name = fn.get("name") or tc.get("name") or "tool"
        call_id = tc.get("id") or fn.get("id")
        raw_args = fn.get("arguments") if "arguments" in fn else tc.get("arguments")
        if isinstance(raw_args, str):
            raw_text = raw_args
            try:
                parsed = json.loads(raw_args) if raw_args.strip() else {}
            except (TypeError, ValueError):
                parsed = None
        elif raw_args is None:
            raw_text, parsed = "", {}
        else:
            parsed = raw_args
            try:
                raw_text = json.dumps(raw_args, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                raw_text = str(raw_args)
        yield str(name), call_id if isinstance(call_id, str) else None, raw_text, parsed


def _spawn_tasks(parsed: Any) -> list[Mapping[str, Any]]:
    """The tasks a ``delegate_task`` spawn call carries (legacy single-goal shape included)."""
    if not isinstance(parsed, Mapping):
        return []
    action = str(parsed.get("action") or "spawn").strip().lower()
    if action not in ("", "spawn"):
        return []
    tasks = parsed.get("tasks")
    if isinstance(tasks, list):
        return [task for task in tasks if isinstance(task, Mapping)]
    if parsed.get("goal"):
        return [parsed]
    return []


def _session_meta(record: Any, segments: Iterable[Any], *, tip_id: Any) -> dict[str, Any]:
    """Stable session metadata for the trace header."""
    lineage_kind = getattr(record.lineage_kind, "value", record.lineage_kind)
    return {
        "id": str(record.session_id),
        "tip_id": str(tip_id),
        "title": record.title,
        "source": record.source,
        "created_source": record.created_source,
        "model": record.model,
        "provider": record.billing_provider,
        "profile": record.profile_name,
        "parent_session_id": record.parent_session_id,
        "lineage_kind": lineage_kind,
        "delegate_from": record.model_config.get("_delegate_from") if isinstance(record.model_config, Mapping) else None,
        "started_at": record.started_at,
        "ended_at": record.ended_at,
        "end_reason": record.end_reason,
        "message_count": record.message_count,
        "tool_call_count": record.tool_call_count,
        "input_tokens": record.input_tokens,
        "output_tokens": record.output_tokens,
        "estimated_cost_usd": record.estimated_cost_usd,
        "actual_cost_usd": record.actual_cost_usd,
        "cwd": record.cwd,
        "git_branch": record.git_branch,
        "segments": [str(segment) for segment in segments],
    }


def _delegate_summaries(persistence: Any, session_id: Any) -> list[dict[str, Any]]:
    """Marked delegate subagent sessions under *session_id*, deterministically ordered."""
    summaries: list[dict[str, Any]] = []
    for child_id in persistence.lineage.delegate_descendant_ids(session_id):
        child = persistence.sessions.get(child_id)
        if child is None:
            continue
        lineage_kind = getattr(child.lineage_kind, "value", child.lineage_kind)
        summaries.append({
            "id": str(child.session_id),
            "parent_session_id": child.parent_session_id,
            "lineage_kind": lineage_kind,
            "source": child.source,
            "started_at": child.started_at,
            "ended_at": child.ended_at,
            "end_reason": child.end_reason,
            "model": child.model,
            "message_count": child.message_count,
            "tool_call_count": child.tool_call_count,
        })
    return sorted(summaries, key=lambda item: (item["started_at"] or 0, item["id"]))


def build_session_trace(
    persistence: Any,
    session_id: str,
    *,
    max_preview_chars: int = DEFAULT_PREVIEW_CHARS,
) -> Optional[dict[str, Any]]:
    """Build the ordered, read-only event trace for one session.

    Returns None when *session_id* resolves to no session row. Reads the session's verified
    compression lineage root-to-tip, skipping rows cloned across segments (same ``message_uid``)
    so a carried tail is traced once. ``persistence`` is an open store handle (a read-only reader
    works); nothing is written.
    """
    resolved = persistence.sessions.resolve_id(str(session_id))
    if not resolved:
        return None
    record = persistence.sessions.get(resolved)
    if record is None:
        return None

    # Trace the whole compression lineage the session belongs to (root -> tip), as resume does.
    tip = persistence.lineage.tip(resolved)
    segments = tuple(persistence.lineage.resume_lineage_ids(tip)) or (resolved,)
    delegates = _delegate_summaries(persistence, tip)
    events: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    turn_index = 0

    def add(event: dict[str, Any]) -> None:
        event["seq"] = len(events)
        events.append(event)

    for index, seg_id in enumerate(segments):
        seg_record = record if seg_id == resolved else persistence.sessions.get(seg_id)
        if seg_record is None:
            continue
        rows = persistence.messages.read_transcript(seg_id, TranscriptRead(view=TranscriptView.ALL))
        archived_count = sum(1 for row in rows if row.visibility is RowVisibility.COMPACTION_ARCHIVED)
        rewound_count = sum(1 for row in rows if row.visibility is RowVisibility.REWOUND)

        for row in (row for row in rows if row.visibility is RowVisibility.ACTIVE):
            uid = row.message_uid
            if uid:
                if uid in seen_uids:
                    continue
                seen_uids.add(uid)
            base = {"session_id": str(seg_id), "row_id": int(row.id), "timestamp": row.timestamp}
            text = _content_text(row.content)

            if row.compressed_summary:
                add({"type": "compression", "detail": "summary", **base, "role": row.role,
                     "preview": _text_preview(text, max_preview_chars), "chars": len(text)})
                continue

            if row.role == "user":
                if row.display_kind == "hidden":
                    continue
                turn_index += 1
                add({"type": "turn", "role": "user", "turn": turn_index, **base,
                     "preview": _text_preview(text, max_preview_chars), "chars": len(text)})
                continue

            if row.role == "assistant":
                calls = list(_tool_calls(row))
                if text.strip() and row.display_kind != "hidden":
                    event = {"type": "turn", "role": "assistant", "turn": turn_index, **base,
                             "preview": _text_preview(text, max_preview_chars), "chars": len(text)}
                    if row.finish_reason:
                        event["finish_reason"] = row.finish_reason
                    if calls:
                        event["tool_calls"] = len(calls)
                    add(event)
                for name, call_id, raw_text, parsed in calls:
                    call = {"type": "tool_call", **base, "tool": name, "call_id": call_id,
                            "arguments_preview": _text_preview(raw_text, max_preview_chars),
                            "arguments_chars": len(raw_text)}
                    if isinstance(parsed, Mapping):
                        call["argument_keys"] = sorted(str(key) for key in parsed)[:50]
                    add(call)
                    if name == "delegate_task":
                        for task_i, task in enumerate(_spawn_tasks(parsed)):
                            goal = _content_text(task.get("goal"))
                            context = _content_text(task.get("context"))
                            spawn = {"type": "subagent_spawn", **base, "call_id": call_id,
                                     "task_index": task_i,
                                     "goal_preview": _text_preview(goal, max_preview_chars),
                                     "goal_chars": len(goal), "context_chars": len(context)}
                            if isinstance(task.get("group"), str) and task["group"]:
                                spawn["group"] = task["group"]
                            add(spawn)
                if row.finish_reason in ERROR_FINISH_REASONS:
                    message = _text_preview(text, max_preview_chars) or (
                        f"assistant turn ended with finish_reason={row.finish_reason}")
                    add({"type": "error", **base, "source": "assistant",
                         "finish_reason": row.finish_reason, "message": message})
                continue

            if row.role == "tool":
                error = _tool_result_error(row.content)
                result = {"type": "tool_result", **base, "tool": row.tool_name,
                          "call_id": row.tool_call_id, "ok": error is None,
                          "preview": _text_preview(_tool_result_text(row.content), max_preview_chars),
                          "chars": len(_content_text(row.content))}
                if row.effect_disposition:
                    result["effect_disposition"] = row.effect_disposition
                if error is not None:
                    result["error"] = error
                add(result)
                if error is not None:
                    add({"type": "error", **base, "source": "tool", "tool": row.tool_name,
                         "call_id": row.tool_call_id, "message": error})
                continue

        if seg_record.compression_failure_error:
            add({"type": "error", "source": "compression", "session_id": str(seg_id),
                 "row_id": None, "timestamp": seg_record.ended_at or seg_record.started_at,
                 "message": _text_preview(str(seg_record.compression_failure_error), max_preview_chars)})

        if index + 1 < len(segments):
            next_id = segments[index + 1]
            next_record = persistence.sessions.get(next_id)
            add({"type": "compression", "detail": "continuation", "session_id": str(seg_id),
                 "row_id": None,
                 "timestamp": seg_record.ended_at or (next_record.started_at if next_record else None),
                 "from_session_id": str(seg_id), "to_session_id": str(next_id),
                 "archived_rows": archived_count, "rewound_rows": rewound_count})

    if record.handoff_error:
        add({"type": "error", "source": "session", "session_id": str(record.session_id),
             "row_id": None, "timestamp": record.ended_at or record.started_at,
             "message": _text_preview(str(record.handoff_error), max_preview_chars)})
    if record.end_reason in ERROR_FINISH_REASONS:
        add({"type": "error", "source": "session", "session_id": str(record.session_id),
             "row_id": None, "timestamp": record.ended_at or record.started_at,
             "message": f"session ended with end_reason={record.end_reason}"})

    counts = Counter(event["type"] for event in events)
    return {
        "version": TRACE_VERSION,
        "session": _session_meta(record, segments, tip_id=tip),
        "delegates": delegates,
        "events": events,
        "event_counts": {name: counts.get(name, 0) for name in EVENT_TYPES},
    }


def render_session_trace_jsonl(trace: Mapping[str, Any]) -> str:
    """JSON Lines: a session header line, then one event per line in trace order."""
    header = {
        "type": "session",
        "version": trace.get("version", TRACE_VERSION),
        **trace["session"],
        "delegates": trace["delegates"],
        "event_count": len(trace["events"]),
        "event_counts": trace["event_counts"],
    }
    lines = [json.dumps(header, ensure_ascii=False)]
    lines.extend(json.dumps(event, ensure_ascii=False) for event in trace["events"])
    return "\n".join(lines) + "\n"


def render_session_trace_json(trace: Mapping[str, Any], *, indent: int = 2) -> str:
    """One JSON document holding ``version``, ``session``, ``delegates``, ``events`` and counts."""
    return json.dumps(trace, ensure_ascii=False, indent=indent)
