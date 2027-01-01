"""The deterministic (no-LLM) fallback's row view and Completed Actions lines.

The 12-line Completed Actions budget is spent on whole entries: a "Called tool(s)" line and the tool outcome
lines answering it stay together. Concatenating every assistant line ahead of every tool outcome let twelve
ordinary assistant replies fill the slice before the first result, so a refused call and a successful one
produced byte-identical handoffs that both said only "Called tool(s): terminal" (#181219).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.compaction.assembly import _typed_user_text
from agent.compaction.attempt import _compact_fallback_turn, _extract_tool_call_name_and_args
from session_rules import turns as _turns, voice_transcripts as _voice_transcripts

Message = dict[str, Any]

FALLBACK_COMPLETED_MAX = 12


@dataclass(frozen=True, slots=True)
class _FallbackRow:
    """One compacted row as the static fallback reads it."""

    label: str
    text: str
    tool_names: list[str]
    human: bool  # a user row somebody typed

    @classmethod
    def of(cls, msg: Message) -> _FallbackRow:
        role, content = msg.get("role", "unknown"), msg.get("content")
        if role == "assistant":
            names = [_extract_tool_call_name_and_args(tc)[0] for tc in (msg.get("tool_calls") or [])]
            return cls("ASSISTANT", _compact_fallback_turn(content), names, False)
        if role != "user":
            return cls(str(role).upper(), _compact_fallback_turn(content), [], False)
        source = _turns.user_row_provenance(msg, for_task=True)
        human = not source.is_synthetic
        if human:
            content = _voice_transcripts.user_row_content(msg, _typed_user_text(source.human_text))
        # Keep results as internal evidence, but do not recursively embed old summaries.
        text = "" if source.is_summary else _compact_fallback_turn(content)
        return cls("USER" if human else "INTERNAL CONTEXT", text, [], human)


class FallbackCompletedActions:
    """Ordered Completed Actions entries: each call line, then the outcome lines of the results answering it."""

    def __init__(self, limit: int = FALLBACK_COMPLETED_MAX) -> None:
        self._limit = limit
        self._entries: list[list[str]] = []
        self._last_call: list[str] | None = None

    def add(self, line: str, *, calls: bool = False) -> None:
        """Add one action line; ``calls`` marks a "Called tool(s)" line that its results may join."""
        self._entries.append([line])
        self._last_call = self._entries[-1] if calls else None

    def outcome(self, line: str, *, paired: bool) -> None:
        """Add one tool outcome: beside the call it answers when paired, else as its own entry."""
        if paired and self._last_call is not None:
            self._last_call.append(line)
        else:
            self._entries.append([line])

    def lines(self) -> list[str]:
        """The entries in order while they fit the line budget; an entry is kept or dropped whole."""
        out: list[str] = []
        for entry in self._entries:
            if len(out) + len(entry) > self._limit:
                break
            out.extend(entry)
        return out
