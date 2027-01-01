"""Tool-call and tool-result rendering for the summarizer prompt (split out of ``agent.compaction.summary``).

The summarizer reads each assistant tool call as ``#N name(args)`` and each result as
``[TOOL RESULT #N name]: ...``; these helpers keep that numbering, the unfinished-call note and the
file-path harvest in one place.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Optional

from agent.compaction.attempt import (
    _collect_paths_from_jsonish,
    _extract_tool_call_name_and_args,
    _redact_compaction_text,
    _tc_get,
)
from agent.compaction.stubs import unfinished_outcome
from session_rules.turns import tool_call_id_variants, tool_result_id_variants

Message = dict[str, Any]


def _tool_call_name(tc: Any) -> str:
    """Name of a dict- or object-shaped tool call; ``""`` when absent."""
    return str(_tc_get(_tc_get(tc, "function", None) or {}, "name", "") or "")


def render_tool_call_for_summary(tc: Any, render_args: Callable[[Any], str], index: Optional[int] = None) -> str:
    """``  #N name(args)`` line for the summarizer; object-shaped calls render as ``name(...)``."""
    prefix = f"  #{index} " if index is not None else "  "
    if not isinstance(tc, dict):
        return f"{prefix}{_tool_call_name(tc) or '?'}(...)"
    fn = tc.get("function", {})
    return f"{prefix}{fn.get('name', '?')}({render_args(fn.get('arguments', ''))})"


def format_tool_result_for_summary(
    msg: Message, call_index: dict[str, tuple[int, str]], content: str,
) -> str:
    """Format a tool result record using ``#N <name>`` when its call ID pairs with an indexed call. The row's
    ``effect_disposition`` never reaches the summarizer, so an unfinished call states it in words."""
    call_id = str(msg.get("tool_call_id") or "")
    name = str(msg.get("name") or msg.get("tool_name") or "")
    num, call_name = next((call_index[v] for v in tool_result_id_variants(call_id) if v in call_index), (None, ""))
    label = f"{call_id} {name}".strip() if num is None else f"#{num} {name or call_name}".rstrip()
    disposition = msg.get("effect_disposition")
    if disposition and (outcome := unfinished_outcome(name or call_name, content, disposition)) and outcome not in content:
        content += f"\n[{outcome}]"
    return f"[TOOL RESULT {label}]: {content}"


def _collect_call_paths(msg: Message, relevant_files: list[str]) -> None:
    for tc in (msg.get("tool_calls") or []) if msg.get("role") == "assistant" else ():
        if args := _redact_compaction_text(_extract_tool_call_name_and_args(tc)[1]):
            try:
                parsed = json.loads(args)
            except (TypeError, ValueError, RecursionError):
                parsed = args
            _collect_paths_from_jsonish(parsed, relevant_files)


def render_tool_calls_for_summary(
    tool_calls: list[Any],
    render_call: Callable[[Any, int], str],
    call_index: dict[str, tuple[int, str]],
    call_count: int,
) -> tuple[str, int]:
    """Render an assistant message's tool calls with sequential ``#N`` numbers and index all ID variants."""
    rendered = []
    for tc in tool_calls:
        call_count += 1
        call_name = _tool_call_name(tc)
        for variant in tool_call_id_variants(tc):
            call_index[variant] = (call_count, call_name)
        rendered.append(render_call(tc, call_count))
    return "\n[Tool calls:\n" + "\n".join(rendered) + "\n]", call_count
