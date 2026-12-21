"""Tests for tools/skill_studio.py — Skill Studio history/restore + deterministic evals."""

import hashlib
import json
import re

import pytest

from tools import skill_studio

SKILL_V1 = """---
name: demo-skill
description: Demo skill for studio tests
version: 1.0.0
---

# Demo Skill

## Procedure

1. Do the thing.

## Verification

Confirm the thing worked. Never delete user data.
"""

SKILL_V2 = """---
name: demo-skill
description: Demo skill for studio tests
version: 1.1.0
---

# Demo Skill

## Procedure

1. Do the new thing.

## Pitfalls

Watch out.

## Verification

Confirm the new thing worked.
"""


@pytest.fixture
def studio_env(tmp_path, monkeypatch):
    """Isolated HERMES_HOME + skills dir for skill_manage and Skill Studio."""
    from agent import skill_utils
    from tools import skill_ledger, skill_usage

    home = tmp_path / "home"
    skills_dir = home / "skills"
    skills_dir.mkdir(parents=True)
    monkeypatch.setattr(skill_studio, "get_hermes_home", lambda: home)
    monkeypatch.setattr(skill_ledger, "get_hermes_home", lambda: home)
    monkeypatch.setattr(skill_usage, "get_hermes_home", lambda: home)
    monkeypatch.setattr("tools.skills_tool.SKILLS_DIR", skills_dir)
    monkeypatch.setattr(skill_utils, "get_all_skills_dirs", lambda: [skills_dir])
    return {"home": home, "skills": skills_dir, "skill_dir": skills_dir / "demo-skill"}


def _create(content=SKILL_V1, name="demo-skill"):
    from tools.skill_manager_tool import skill_manage

    return json.loads(skill_manage(action="create", name=name, content=content))


def _edit(name="demo-skill", content=SKILL_V2):
    from tools.skill_manager_tool import skill_manage

    return json.loads(skill_manage(action="edit", name=name, content=content))


def _patch(name="demo-skill", old="Do the thing.", new="Do the new thing."):
    from tools.skill_manager_tool import skill_manage

    return json.loads(
        skill_manage(action="patch", name=name, old_string=old, new_string=new)
    )


# --- Version history ----------------------------------------------------------


def test_create_records_no_history_and_edits_snapshot_previous_content(studio_env):
    skill_dir = studio_env["skill_dir"]
    assert _create()["success"] is True
    assert skill_studio.list_snapshots(skill_dir) == []
    assert not (studio_env["home"] / "skills_history").exists()

    assert _patch()["success"] is True
    entries = skill_studio.list_snapshots(skill_dir)
    assert len(entries) == 1
    entry = entries[0]
    assert re.fullmatch(r"\d{8}T\d{12}Z-[0-9a-f]{12}\.md", entry["snapshot"])
    assert entry["sha256"] == hashlib.sha256(SKILL_V1.encode("utf-8")).hexdigest()
    assert entry["action"] == "patch"
    assert entry["bytes"] == len(SKILL_V1.encode("utf-8"))
    hdir = studio_env["home"] / "skills_history" / "demo-skill"
    snapshot_path = hdir / entry["snapshot"]
    assert snapshot_path.read_text(encoding="utf-8") == SKILL_V1
    index = json.loads((hdir / "index.json").read_text(encoding="utf-8"))
    assert [e["snapshot"] for e in index["entries"]] == [entry["snapshot"]]

    patched_content = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert _edit()["success"] is True
    entries = skill_studio.list_snapshots(skill_dir)
    assert len(entries) == 2
    # Newest first: the full rewrite saved the content the patch produced.
    assert entries[0]["action"] == "edit"
    assert entries[0]["sha256"] == hashlib.sha256(patched_content.encode("utf-8")).hexdigest()
    assert (hdir / entries[0]["snapshot"]).read_text(encoding="utf-8") == patched_content
    assert entries[1] == entry


def test_snapshot_dedupes_identical_content_and_index_rebuild(studio_env):
    skill_dir = studio_env["skill_dir"]
    skill_dir.mkdir(parents=True)
    first = skill_studio.snapshot_skill_md(skill_dir, SKILL_V1, action="edit")
    assert skill_studio.snapshot_skill_md(skill_dir, SKILL_V1, action="patch") == first
    assert len(skill_studio.list_snapshots(skill_dir)) == 1

    second = skill_studio.snapshot_skill_md(skill_dir, SKILL_V2, action="edit")
    assert second != first
    assert [e["snapshot"] for e in skill_studio.list_snapshots(skill_dir)] == [second, first]

    # Corrupt/missing index falls back to reading the snapshot files.
    (skill_studio.history_dir_for(skill_dir) / "index.json").unlink()
    rebuilt = skill_studio.list_snapshots(skill_dir)
    assert [e["snapshot"] for e in rebuilt] == [second, first]
    assert all(e["action"] == "unknown" for e in rebuilt)
    assert rebuilt[0]["sha256"] == hashlib.sha256(SKILL_V2.encode("utf-8")).hexdigest()


def test_history_dir_is_sanitized_under_hermes_home(studio_env):
    root = studio_env["home"] / "skills_history"
    hdir = skill_studio.history_dir_for(studio_env["skills"] / "weird skill name")
    assert hdir == root / "weird_skill_name"
    assert hdir.is_relative_to(skill_studio.history_root())


def test_restore_round_trip_snapshots_current_first_and_refuses_traversal(studio_env):
    skill_dir = studio_env["skill_dir"]
    assert _create()["success"] is True
    assert _edit()["success"] is True
    entries = skill_studio.list_snapshots(skill_dir)
    assert len(entries) == 1

    ok, message = skill_studio.restore_snapshot(skill_dir, entries[0]["snapshot"])
    assert ok is True
    assert "pre-restore" in message
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == SKILL_V1

    history = skill_studio.list_snapshots(skill_dir)
    assert len(history) == 2
    assert history[0]["action"] == "pre-restore"
    newest = skill_studio.history_dir_for(skill_dir) / history[0]["snapshot"]
    assert newest.read_text(encoding="utf-8") == SKILL_V2

    # Restoring with a sha256 prefix works; restoring the same content is a no-op.
    v2_sha = hashlib.sha256(SKILL_V2.encode("utf-8")).hexdigest()[:12]
    ok, message = skill_studio.restore_snapshot(skill_dir, v2_sha)
    assert ok is True
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == SKILL_V2
    ok, message = skill_studio.restore_snapshot(skill_dir, v2_sha)
    assert ok is True
    assert "already matches" in message
    # No new snapshot on the no-op; one new pre-restore snapshot from the V1 -> V2 restore.
    assert len(skill_studio.list_snapshots(skill_dir)) == 3

    count_before = len(skill_studio.list_snapshots(skill_dir))
    current = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    for bad in ("../SKILL.md", "/etc/passwd", "sub/dir.md", "", "....", "no-such-snap"):
        ok, message = skill_studio.restore_snapshot(skill_dir, bad)
        assert ok is False, bad
        assert "snapshot" in message.lower()
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == current
    assert len(skill_studio.list_snapshots(skill_dir)) == count_before


def test_resolve_snapshot_prefix_and_ambiguity(studio_env):
    skill_dir = studio_env["skills"] / "demo-skill"
    skill_dir.mkdir(parents=True)
    hdir = skill_studio.history_dir_for(skill_dir)
    hdir.mkdir(parents=True)
    names = [
        "20260101T000000000000Z-aaaaaaaaaaaa.md",
        "20260102T000000000000Z-aaaaaaaaaaaa.md",
    ]
    for name in names:
        (hdir / name).write_text("content", encoding="utf-8")
    (hdir / "index.json").write_text(
        json.dumps({
            "version": 1,
            "entries": [
                {"snapshot": name, "sha256": "a" * 64, "ts": f"2026-01-0{i + 1}T00:00:00+00:00",
                 "bytes": 7, "action": "edit"}
                for i, name in enumerate(names)
            ],
        }),
        encoding="utf-8",
    )
    assert skill_studio.resolve_snapshot(skill_dir, "20260101") == names[0]
    with pytest.raises(skill_studio.SkillStudioError, match="ambiguous"):
        skill_studio.resolve_snapshot(skill_dir, "aaaa")
    with pytest.raises(skill_studio.SkillStudioError, match="Invalid snapshot id"):
        skill_studio.resolve_snapshot(skill_dir, "../x.md")


# --- Deterministic evals ------------------------------------------------------


def _skill_dir(tmp_path, content=SKILL_V1, name="demo-skill"):
    skill_dir = tmp_path / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")
    return skill_dir


def test_eval_passes_all_assertion_types(tmp_path):
    skill_dir = _skill_dir(tmp_path)
    (skill_dir / "evals.yaml").write_text(
        """\
cases:
  - name: structure
    description: basic shape
    frontmatter_valid: true
    frontmatter_required: [name, description, version]
    required_phrases:
      - "## Verification"
    forbidden_phrases:
      - "TODO"
    required_patterns:
      - "^## Procedure"
    forbidden_patterns:
      - "\\\\bFIXME\\\\b"
    min_length: 100
    max_length: 5000
  - name: single-phrase
    required_phrases: "Never delete user data."
""",
        encoding="utf-8",
    )
    report = skill_studio.run_evals(skill_dir)
    assert report["passed"] is True
    assert report["cases_passed"] == 2
    assert report["cases_total"] == 2
    assert report["skill"] == "demo-skill"
    assert report["file"].endswith("evals.yaml")
    first = report["cases"][0]
    assert first["name"] == "structure"
    assert first["description"] == "basic shape"
    assert {
        c["assertion"] for c in first["checks"]
    } == {
        "frontmatter_valid", "frontmatter_required", "required_phrases",
        "forbidden_phrases", "required_patterns", "forbidden_patterns",
        "min_length", "max_length",
    }
    assert all(c["ok"] for c in first["checks"])
    assert [c["assertion"] for c in report["cases"][1]["checks"]] == ["required_phrases"]


def test_eval_reports_failures_with_details(tmp_path):
    skill_dir = _skill_dir(tmp_path)
    (skill_dir / "evals.yaml").write_text(
        """\
cases:
  - name: broken
    frontmatter_required: [name, version, missing_key]
    required_phrases: ["NOT PRESENT"]
    forbidden_phrases: ["Never delete user data."]
    required_patterns: ["^## Nonexistent"]
    forbidden_patterns: ["Procedure"]
    min_length: 100000
  - name: too-long
    max_length: 10
""",
        encoding="utf-8",
    )
    report = skill_studio.run_evals(skill_dir)
    assert report["passed"] is False
    assert report["cases_passed"] == 0
    checks = {c["assertion"]: c for c in report["cases"][0]["checks"]}
    assert checks["frontmatter_required"]["ok"] is False
    assert "missing_key" in checks["frontmatter_required"]["detail"]
    assert "NOT PRESENT" in checks["required_phrases"]["detail"]
    assert "Never delete user data." in checks["forbidden_phrases"]["detail"]
    assert "^## Nonexistent" in checks["required_patterns"]["detail"]
    assert "Procedure" in checks["forbidden_patterns"]["detail"]
    assert "minimum 100000" in checks["min_length"]["detail"]
    assert report["cases"][1]["checks"][0]["ok"] is False
    assert "maximum 10" in report["cases"][1]["checks"][0]["detail"]


def test_eval_frontmatter_validity_failure(tmp_path):
    bad = "---\nname: demo-skill\n---\n\n# Body\n"
    skill_dir = _skill_dir(tmp_path, content=bad)
    (skill_dir / "evals.yaml").write_text(
        "cases:\n  - name: fm\n    frontmatter_valid: true\n", encoding="utf-8"
    )
    report = skill_studio.run_evals(skill_dir)
    assert report["passed"] is False
    detail = report["cases"][0]["checks"][0]["detail"]
    assert "description" in detail

    (skill_dir / "SKILL.md").write_text("no frontmatter at all\n", encoding="utf-8")
    report = skill_studio.run_evals(skill_dir)
    assert report["passed"] is False
    assert "opening" in report["cases"][0]["checks"][0]["detail"]


@pytest.mark.parametrize("text, match", [
    ("cases:\n  - name: a\n    requried_phrases: [x]\n", "unknown key"),
    ("cases:\n  - required_phrases: [x]\n", "needs a non-empty 'name'"),
    ("cases:\n  - name: a\n    required_phrases: [x]\n  - name: a\n    forbidden_phrases: [y]\n",
     "duplicate case name"),
    ("cases:\n  - name: a\n    description: nothing\n", "no assertions"),
    ("cases:\n  - name: a\n    required_patterns: ['(']\n", "invalid regex"),
    ("cases:\n  - name: a\n    min_length: '10'\n", "non-negative integer"),
    ("cases: []\n", "non-empty list"),
    ("- name: a\n", "expected a mapping"),
    ("cases:\n  - name: a\n    required_phrases: ['']\n", "non-empty strings"),
])
def test_eval_config_errors(tmp_path, text, match):
    path = tmp_path / "evals.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(skill_studio.SkillStudioError, match=match):
        skill_studio.load_eval_cases(path)


def test_eval_json_file_and_missing_file(tmp_path):
    skill_dir = _skill_dir(tmp_path)
    with pytest.raises(skill_studio.SkillStudioError, match="No eval file found"):
        skill_studio.run_evals(skill_dir)

    (skill_dir / "evals.json").write_text(
        json.dumps({"cases": [{
            "name": "json-case", "required_phrases": ["Demo Skill"],
            "forbidden_phrases": ["TODO"], "min_length": 10, "max_length": 2000,
        }]}),
        encoding="utf-8",
    )
    report = skill_studio.run_evals(skill_dir)
    assert report["passed"] is True
    assert report["file"].endswith("evals.json")
