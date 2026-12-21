"""Skill Studio: per-skill SKILL.md version history + deterministic eval cases.

History: every edit to a skill's SKILL.md through Hermes's own writer paths
(``skill_manage``, the dashboard editor, the learning-page editor) snapshots the
previous content into ``~/.hermes/skills_history/<skill>/<UTC timestamp>-<sha12>.md``
with an ``index.json`` beside it. ``hermes skills history`` lists snapshots and
``hermes skills restore`` writes one back atomically (after snapshotting the
current content first).

Evals: an optional ``evals.yaml`` / ``evals.yml`` / ``evals.json`` next to a
skill's SKILL.md holds named cases of deterministic assertions over the skill
content (required/forbidden phrases and regexes, frontmatter validity/keys,
length bounds). ``hermes skills eval`` runs them — no model calls, no network.

Both are opt-in: nothing is stored until a skill is edited or an eval file exists.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional

from hermes_constants import get_hermes_home, mkdir_under_hermes_home
from utils import atomic_write_text
import hermes_yaml as yaml
from agent.skill_utils import parse_frontmatter

logger = logging.getLogger(__name__)

HISTORY_DIRNAME = "skills_history"
EVAL_FILENAMES = ("evals.yaml", "evals.yml", "evals.json")
_SNAPSHOT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.md$")
_KEY_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")

_ASSERTION_KEYS = (
    "frontmatter_valid", "frontmatter_required", "min_length", "max_length",
    "required_phrases", "forbidden_phrases", "required_patterns", "forbidden_patterns",
)
_CASE_KEYS = frozenset(("name", "description", *_ASSERTION_KEYS))


class SkillStudioError(ValueError):
    """A user-facing Skill Studio problem (bad snapshot id, bad eval file, ...)."""


# --- Version history ----------------------------------------------------------

def history_root() -> Path:
    """Per-profile history store: ``<HERMES_HOME>/skills_history``."""
    return get_hermes_home() / HISTORY_DIRNAME


def _history_key(skill_dir: Path) -> str:
    """Filesystem-safe history directory name for a skill (never a path)."""
    key = _KEY_SAFE_RE.sub("_", Path(skill_dir).name).strip("._")
    return key or "skill"


def history_dir_for(skill_dir: Path) -> Path:
    """History directory for *skill_dir* (always directly under ``history_root()``)."""
    return history_root() / _history_key(skill_dir)


def _snapshot_path(hdir: Path, name: str) -> Path:
    """Validated snapshot path inside *hdir*; refuses traversal/odd names."""
    if not isinstance(name, str) or not _SNAPSHOT_RE.match(name):
        raise SkillStudioError(f"Invalid snapshot id: {name!r}")
    path = (hdir / name).resolve()
    if not path.is_relative_to(hdir.resolve()):
        raise SkillStudioError(f"Invalid snapshot id: {name!r}")
    return path


def _scan_history_dir(hdir: Path) -> list[dict[str, Any]]:
    """Rebuild index rows from snapshot files when index.json is absent/corrupt."""
    rows: list[dict[str, Any]] = []
    try:
        files = sorted(hdir.glob("*.md"))
    except OSError:
        return []
    for path in files:
        if not _SNAPSHOT_RE.match(path.name):
            continue
        try:
            data = path.read_bytes()
            mtime = path.stat().st_mtime
        except OSError:
            continue
        rows.append({
            "snapshot": path.name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "ts": datetime.fromtimestamp(mtime, UTC).isoformat(),
            "bytes": len(data),
            "action": "unknown",
        })
    rows.sort(key=lambda r: (r["ts"], r["snapshot"]))
    return rows


def _read_index(hdir: Path) -> list[dict[str, Any]]:
    """Index entries (chronological) whose snapshot files still exist."""
    if not hdir.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    try:
        raw = json.loads((hdir / "index.json").read_text(encoding="utf-8-sig"))
        rows = raw.get("entries") if isinstance(raw, dict) else raw
        if isinstance(rows, list):
            entries = [e for e in rows if isinstance(e, dict) and isinstance(e.get("snapshot"), str)]
    except (OSError, ValueError):
        entries = []
    if not entries:
        entries = _scan_history_dir(hdir)
    live: list[dict[str, Any]] = []
    for entry in entries:
        try:
            if _snapshot_path(hdir, entry["snapshot"]).is_file():
                live.append(entry)
        except SkillStudioError:
            continue
    live.sort(key=lambda e: (str(e.get("ts") or ""), str(e.get("snapshot") or "")))
    return live


def _write_index(hdir: Path, entries: list[dict[str, Any]]) -> None:
    payload = {"version": 1, "entries": entries}
    atomic_write_text(
        hdir / "index.json",
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        preserve_mode=True,
        create_mode=0o644,
    )


def list_snapshots(skill_dir: Path) -> list[dict[str, Any]]:
    """Snapshots for *skill_dir*, newest first."""
    return list(reversed(_read_index(history_dir_for(skill_dir))))


def snapshot_skill_md(skill_dir: Path, content: str, *, action: str = "edit") -> str:
    """Save *content* as a history snapshot for the skill; return its file name.

    A snapshot byte-identical to the newest existing one is collapsed (returns that
    file name instead of writing a duplicate). Raises on I/O failure so callers that
    need a durable pre-restore copy can fail closed; the writer hook wraps this in
    a best-effort suppress.
    """
    hdir = history_dir_for(skill_dir)
    data = content.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    entries = _read_index(hdir)
    if entries and entries[-1].get("sha256") == digest:
        return str(entries[-1]["snapshot"])
    mkdir_under_hermes_home(hdir)
    now = datetime.now(UTC)
    filename = f"{now.strftime('%Y%m%dT%H%M%S%fZ')}-{digest[:12]}.md"
    atomic_write_text(
        _snapshot_path(hdir, filename), content, preserve_mode=True, create_mode=0o644
    )
    entries.append({
        "snapshot": filename,
        "sha256": digest,
        "ts": now.isoformat(),
        "bytes": len(data),
        "action": action,
    })
    _write_index(hdir, entries)
    return filename


def resolve_snapshot(skill_dir: Path, ref: str) -> str:
    """Resolve an exact snapshot file name, or a unique prefix of a file name or sha256."""
    ref = (ref or "").strip() if isinstance(ref, str) else ""
    if not ref or "/" in ref or "\\" in ref or "\x00" in ref:
        raise SkillStudioError(f"Invalid snapshot id: {ref!r}")
    entries = _read_index(history_dir_for(skill_dir))
    names = [str(e["snapshot"]) for e in entries]
    if ref in names:
        return ref
    if _SNAPSHOT_RE.match(ref):
        raise SkillStudioError(
            f"No snapshot named {ref!r} for skill '{Path(skill_dir).name}'."
        )
    lowered = ref.lower()
    matches = list(dict.fromkeys(
        str(e["snapshot"]) for e in entries
        if str(e["snapshot"]).startswith(ref) or str(e.get("sha256", "")).startswith(lowered)
    ))
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise SkillStudioError(
            f"Snapshot reference '{ref}' is ambiguous ({len(matches)} matches); "
            "pass a longer prefix or the full file name."
        )
    raise SkillStudioError(
        f"No snapshot matching {ref!r} for skill '{Path(skill_dir).name}'."
    )


def read_snapshot(skill_dir: Path, snapshot: str) -> str:
    """Read a snapshot file (validated snapshot id) for *skill_dir*."""
    path = _snapshot_path(history_dir_for(skill_dir), snapshot)
    if not path.is_file():
        raise SkillStudioError(
            f"Snapshot {snapshot!r} not found for skill '{Path(skill_dir).name}'."
        )
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SkillStudioError(f"Cannot read snapshot {snapshot!r}: {exc}") from exc


def restore_snapshot(skill_dir: Path, snapshot_ref: str) -> tuple[bool, str]:
    """Restore SKILL.md from a history snapshot -> ``(ok, message)``.

    Snapshots the current SKILL.md (action ``pre-restore``) BEFORE writing, so the
    restore is itself undoable; the write is atomic and preserves file mode.
    """
    skill_dir = Path(skill_dir)
    skill_md = skill_dir / "SKILL.md"
    try:
        current = skill_md.read_text(encoding="utf-8-sig")
    except OSError as exc:
        return False, f"Cannot read {skill_md}: {exc}"
    try:
        filename = resolve_snapshot(skill_dir, snapshot_ref)
        restored = read_snapshot(skill_dir, filename)
    except SkillStudioError as exc:
        return False, str(exc)
    if restored == current:
        return True, f"'{skill_dir.name}' SKILL.md already matches snapshot {filename}; nothing to do."
    try:
        backup = snapshot_skill_md(skill_dir, current, action="pre-restore")
    except (OSError, RuntimeError, SkillStudioError) as exc:
        return False, (
            f"Could not snapshot the current SKILL.md before restoring ({exc}); "
            "nothing was changed."
        )
    try:
        atomic_write_text(skill_md, restored, preserve_mode=True, create_mode=0o644)
    except OSError as exc:
        return False, f"Failed to write {skill_md}: {exc}"
    return True, (
        f"Restored '{skill_dir.name}' SKILL.md from snapshot {filename}; "
        f"the previous content was saved as pre-restore snapshot {backup}."
    )


# --- Deterministic eval cases -------------------------------------------------

def find_eval_file(skill_dir: Path) -> Optional[Path]:
    """First existing ``evals.{yaml,yml,json}`` next to the skill's SKILL.md."""
    for name in EVAL_FILENAMES:
        path = Path(skill_dir) / name
        if path.is_file():
            return path
    return None


def _str_list(path: Path, case_name: str, key: str, value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise SkillStudioError(
            f"{path}: case {case_name!r} '{key}' must be a string or list of strings."
        )
    return list(value)


def _normalize_case(
    path: Path, index: int, raw: Any, seen: set[str]
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise SkillStudioError(f"{path}: cases[{index}] must be a mapping.")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise SkillStudioError(f"{path}: cases[{index}] needs a non-empty 'name'.")
    name = name.strip()
    if name in seen:
        raise SkillStudioError(f"{path}: duplicate case name {name!r}.")
    seen.add(name)
    unknown = sorted(set(raw) - _CASE_KEYS)
    if unknown:
        raise SkillStudioError(
            f"{path}: case {name!r} has unknown key(s): {', '.join(unknown)}."
        )
    description = raw.get("description")
    case: dict[str, Any] = {
        "name": name,
        "description": description if isinstance(description, str) else "",
    }
    if "frontmatter_valid" in raw:
        if not isinstance(raw["frontmatter_valid"], bool):
            raise SkillStudioError(
                f"{path}: case {name!r} 'frontmatter_valid' must be true or false."
            )
        case["frontmatter_valid"] = raw["frontmatter_valid"]
    if "frontmatter_required" in raw:
        case["frontmatter_required"] = _str_list(
            path, name, "frontmatter_required", raw["frontmatter_required"]
        )
    for key in ("required_phrases", "forbidden_phrases"):
        if key in raw:
            values = _str_list(path, name, key, raw[key])
            if any(not v for v in values):
                raise SkillStudioError(
                    f"{path}: case {name!r} '{key}' entries must be non-empty strings."
                )
            case[key] = values
    for key in ("required_patterns", "forbidden_patterns"):
        if key in raw:
            values = _str_list(path, name, key, raw[key])
            for pattern in values:
                try:
                    re.compile(pattern, re.MULTILINE)
                except re.error as exc:
                    raise SkillStudioError(
                        f"{path}: case {name!r} '{key}' has invalid regex {pattern!r}: {exc}"
                    ) from exc
            case[key] = values
    for key in ("min_length", "max_length"):
        if key in raw:
            value = raw[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise SkillStudioError(
                    f"{path}: case {name!r} '{key}' must be a non-negative integer."
                )
            case[key] = value
    if (
        "min_length" in case
        and "max_length" in case
        and case["min_length"] > case["max_length"]
    ):
        raise SkillStudioError(
            f"{path}: case {name!r} min_length exceeds max_length."
        )
    if not any(key in case for key in _ASSERTION_KEYS):
        raise SkillStudioError(f"{path}: case {name!r} has no assertions.")
    return case


def load_eval_cases(path: Path) -> list[dict[str, Any]]:
    """Parse and validate an evals yaml/json file -> normalized cases."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SkillStudioError(f"Cannot read eval file {path}: {exc}") from exc
    try:
        if path.suffix.lower() == ".json":
            data = json.loads(text)
        else:
            data = yaml.safe_load(text)
    except (ValueError, TypeError, yaml.YAMLError) as exc:
        raise SkillStudioError(f"Could not parse eval file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SkillStudioError(f"{path}: expected a mapping with a 'cases' list.")
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise SkillStudioError(f"{path}: 'cases' must be a non-empty list.")
    seen: set[str] = set()
    return [
        _normalize_case(path, index, raw, seen)
        for index, raw in enumerate(raw_cases)
    ]


def _frontmatter_dict(content: str) -> dict[str, Any]:
    try:
        fm, _ = parse_frontmatter(content)
        return fm if isinstance(fm, dict) else {}
    except (ValueError, TypeError, yaml.YAMLError):
        logger.debug("skill_studio: frontmatter parse failed", exc_info=True)
        return {}


def _frontmatter_validity(content: str) -> tuple[bool, str]:
    """Strict validity for an assertion: closed YAML mapping with name+description."""
    text = content.removeprefix("\ufeff")
    if not text.startswith("---"):
        return False, "missing opening '---' frontmatter fence"
    end = re.search(r"\n---\s*\n", text[3:])
    if not end:
        return False, "frontmatter is not closed with a '---' line"
    block = text[3:3 + end.start()]
    try:
        fm = yaml.safe_load(block)
    except (ValueError, TypeError, yaml.YAMLError) as exc:
        return False, f"frontmatter is not valid YAML: {exc}"
    if not isinstance(fm, dict) or not fm:
        return False, "frontmatter is not a YAML mapping"
    missing = [
        key for key in ("name", "description")
        if not isinstance(fm.get(key), str) or not fm[key].strip()
    ]
    if missing:
        return False, f"frontmatter is missing non-empty: {', '.join(missing)}"
    return True, "frontmatter is valid"


def _frontmatter_required(content: str, keys: list[str]) -> tuple[bool, str]:
    fm = _frontmatter_dict(content)
    missing = []
    for key in keys:
        value = fm.get(key)
        if (
            value is None
            or (isinstance(value, str) and not value.strip())
            or (isinstance(value, (list, dict)) and not value)
        ):
            missing.append(key)
    if missing:
        return False, f"missing/empty: {', '.join(missing)}"
    return True, "all required keys present"


def evaluate_case(content: str, case: dict[str, Any]) -> dict[str, Any]:
    """Run one normalized eval case against SKILL.md *content*."""
    checks: list[dict[str, Any]] = []
    if "frontmatter_valid" in case:
        valid, detail = _frontmatter_validity(content)
        expected = case["frontmatter_valid"]
        ok = valid == expected
        checks.append({
            "assertion": "frontmatter_valid", "ok": ok,
            "detail": detail if not ok else ("frontmatter is valid" if expected else "frontmatter is invalid as expected"),
        })
    if "frontmatter_required" in case:
        ok, detail = _frontmatter_required(content, case["frontmatter_required"])
        checks.append({"assertion": "frontmatter_required", "ok": ok, "detail": detail})
    if "required_phrases" in case:
        missing = [p for p in case["required_phrases"] if p not in content]
        checks.append({
            "assertion": "required_phrases", "ok": not missing,
            "detail": f"missing phrase(s): {', '.join(repr(p) for p in missing)}" if missing else "all phrases present",
        })
    if "forbidden_phrases" in case:
        found = [p for p in case["forbidden_phrases"] if p in content]
        checks.append({
            "assertion": "forbidden_phrases", "ok": not found,
            "detail": f"found forbidden phrase(s): {', '.join(repr(p) for p in found)}" if found else "no forbidden phrases",
        })
    if "required_patterns" in case:
        missing = [p for p in case["required_patterns"] if not re.search(p, content, re.MULTILINE)]
        checks.append({
            "assertion": "required_patterns", "ok": not missing,
            "detail": f"unmatched pattern(s): {', '.join(repr(p) for p in missing)}" if missing else "all patterns matched",
        })
    if "forbidden_patterns" in case:
        found = [p for p in case["forbidden_patterns"] if re.search(p, content, re.MULTILINE)]
        checks.append({
            "assertion": "forbidden_patterns", "ok": not found,
            "detail": f"matched forbidden pattern(s): {', '.join(repr(p) for p in found)}" if found else "no forbidden patterns",
        })
    if "min_length" in case:
        length, floor = len(content), case["min_length"]
        checks.append({
            "assertion": "min_length", "ok": length >= floor,
            "detail": f"{length} chars (minimum {floor})",
        })
    if "max_length" in case:
        length, ceiling = len(content), case["max_length"]
        checks.append({
            "assertion": "max_length", "ok": length <= ceiling,
            "detail": f"{length} chars (maximum {ceiling})",
        })
    return {
        "name": case["name"],
        "description": case.get("description", ""),
        "passed": all(c["ok"] for c in checks),
        "checks": checks,
    }


def run_evals(skill_dir: Path, eval_file: Optional[Path] = None) -> dict[str, Any]:
    """Load and run a skill's saved eval cases against its SKILL.md (deterministic)."""
    skill_dir = Path(skill_dir)
    path = Path(eval_file) if eval_file else find_eval_file(skill_dir)
    if path is None or not path.is_file():
        raise SkillStudioError(
            f"No eval file found for skill '{skill_dir.name}'. Expected one of "
            f"{', '.join(EVAL_FILENAMES)} next to SKILL.md in {skill_dir}."
        )
    skill_md = skill_dir / "SKILL.md"
    try:
        content = skill_md.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SkillStudioError(f"Cannot read {skill_md}: {exc}") from exc
    cases = load_eval_cases(path)
    results = [evaluate_case(content, case) for case in cases]
    passed = sum(1 for result in results if result["passed"])
    return {
        "skill": skill_dir.name,
        "file": str(path),
        "passed": passed == len(results),
        "cases_passed": passed,
        "cases_total": len(results),
        "cases": results,
    }
