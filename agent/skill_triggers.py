"""Skill event triggers: a skill whose SKILL.md frontmatter declares ``event_triggers:`` is loaded
into the next turn's context when the matching event fires.

v0 supports one event path: ``pre_llm_call`` (turn start), the hook whose returned context
``agent.turn_context._collect_pre_llm_call_context`` already injects into the user message. A skill
fires once per session; later turns skip it. Skills without ``event_triggers:`` are unaffected.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

# Events a skill may subscribe to. An unknown event name in a skill's frontmatter is ignored, so a
# later release can add events without breaking older skills.
SKILL_TRIGGER_EVENTS = frozenset({"pre_llm_call"})

MAX_TRIGGER_BODY_CHARS = 4000
MAX_TRIGGER_TOTAL_CHARS = 8000
_TRUNCATED_MARKER = "\n[truncated]"
_SKIP_PARTS = {".git", ".github", ".hub", ".archive", ".locks", "__pycache__", "node_modules"}


@dataclass(frozen=True)
class TriggeredSkill:
    """One skill whose frontmatter declares the event being dispatched."""

    name: str
    path: Path
    body: str


def normalize_triggers(raw: Any) -> list[str]:
    """Event names from a frontmatter ``event_triggers:`` value.

    Accepts a list of event-name strings, a list of ``{event: <name>}`` dicts (other keys ignored), or
    a single string. Lowercased, stripped, deduped, order kept; junk entries dropped.
    """
    if raw is None:
        return []
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out: list[str] = []
    for item in items:
        if isinstance(item, dict):
            item = item.get("event")
        if not isinstance(item, str):
            continue
        name = item.strip().lower()
        if name and name not in out:
            out.append(name)
    return out


def skill_triggers(frontmatter: Any) -> list[str]:
    """The known event names a skill's frontmatter declares."""
    if not isinstance(frontmatter, dict):
        return []
    return [event for event in normalize_triggers(frontmatter.get("event_triggers")) if event in SKILL_TRIGGER_EVENTS]


def _skill_roots() -> list[Path]:
    from agent.skill_utils import get_all_skills_dirs

    return [d for d in get_all_skills_dirs() if d.is_dir()]


def _iter_skill_files(roots: Iterable[Path]):
    seen: set[Path] = set()
    for root in roots:
        for skill_md in sorted(Path(root).rglob("SKILL.md")):
            if _SKIP_PARTS & set(skill_md.parts):
                continue
            directory = skill_md.parent.resolve()
            if directory in seen:
                continue
            seen.add(directory)
            yield skill_md


def iter_triggered_skills(
    event: str,
    *,
    roots: Optional[Iterable[Path]] = None,
    disabled: Optional[set[str]] = None,
) -> list[TriggeredSkill]:
    """Skills whose frontmatter declares *event*, in root/name order, honouring the skill offer gates."""
    event = str(event).strip().lower()
    if event not in SKILL_TRIGGER_EVENTS:
        return []
    from agent.skill_utils import (
        get_disabled_skill_names,
        parse_frontmatter,
        skill_matches_apps,
        skill_matches_environment,
        skill_matches_platform,
    )

    disabled_names = get_disabled_skill_names() if disabled is None else disabled
    found: list[TriggeredSkill] = []
    for skill_md in _iter_skill_files(roots if roots is not None else _skill_roots()):
        try:
            text = skill_md.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        frontmatter, body = parse_frontmatter(text)
        if event not in skill_triggers(frontmatter):
            continue
        name = str(frontmatter.get("name") or skill_md.parent.name)
        if name in disabled_names:
            continue
        if not (
            skill_matches_platform(frontmatter)
            and skill_matches_environment(frontmatter)
            and skill_matches_apps(frontmatter)
        ):
            continue
        clean = body.strip()
        if len(clean) > MAX_TRIGGER_BODY_CHARS:
            clean = clean[:MAX_TRIGGER_BODY_CHARS].rstrip() + _TRUNCATED_MARKER
        if not clean:
            continue
        found.append(TriggeredSkill(name=name, path=skill_md, body=clean))
    return found


def render_trigger_context(
    event: str, *, agent: Any = None, max_total_chars: int = MAX_TRIGGER_TOTAL_CHARS
) -> str:
    """Context block for every skill triggered by *event*; "" when none.

    With an *agent*, each skill fires once per session: its name is recorded in
    ``agent._skill_triggers_fired`` (a set created on first use) and skipped on later turns.
    """
    skills = iter_triggered_skills(event)
    if not skills:
        return ""
    fired: Optional[set[str]] = None
    if agent is not None:
        candidate = getattr(agent, "_skill_triggers_fired", None)
        if isinstance(candidate, set):
            fired = candidate
        else:
            fired = set()
            try:
                agent._skill_triggers_fired = fired
            except (AttributeError, TypeError):
                fired = None
    parts: list[str] = []
    used = 0
    omitted = 0
    for skill in skills:
        if fired is not None and skill.name in fired:
            continue
        header = (
            f'[SKILL TRIGGER] The skill "{skill.name}" declares event_triggers: {event}. '
            "Its instructions follow."
        )
        block = f"{header}\n\n{skill.body}"
        if parts and max_total_chars > 0 and used + len(block) > max_total_chars:
            omitted += 1
            continue
        parts.append(block)
        used += len(block)
        if fired is not None:
            fired.add(skill.name)
    if omitted:
        parts.append(f"[SKILL TRIGGER] {omitted} more triggered skill(s) omitted (context cap reached).")
    return "\n\n".join(parts)
