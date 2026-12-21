"""Hardening for the official optional-skill repair path (#33463): lock depth cap, index collisions, backups."""

from __future__ import annotations

import json
import logging
import os
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from tools.skills_hub_models import _normalize_lock_install_path
from tools import skills_sync_optional as optional


def _write_skill(tree: Path, name: str, frontmatter_name: str, body: str = "body\n") -> Path:
    skill_dir = tree / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {frontmatter_name}\ndescription: test\n---\n{body}", encoding="utf-8")
    return skill_dir


class TestLockInstallPathDepth:
    def test_official_nesting_is_accepted(self):
        assert _normalize_lock_install_path("mlops/training/demo", "demo") == "mlops/training/demo"
        assert _normalize_lock_install_path("a/b/c/demo", "demo") == "a/b/c/demo"

    def test_nesting_beyond_the_cap_is_refused(self):
        with pytest.raises(ValueError, match="Unsafe install path"):
            _normalize_lock_install_path("a/b/c/d/demo", "demo")

    def test_traversal_stays_refused(self):
        with pytest.raises(ValueError):
            _normalize_lock_install_path("a/../demo", "demo")


class TestOptionalSkillIndexCollision:
    def test_colliding_folder_name_logs_the_shadowing(self, tmp_path, caplog):
        optional_dir = tmp_path / "optional-skills"
        _write_skill(optional_dir / "data", "foo", "foo-data")
        _write_skill(optional_dir / "mlops" / "training", "foo", "foo-mlops")
        with patch("tools.skills_sync._get_optional_dir", return_value=optional_dir):
            with caplog.at_level(logging.WARNING, logger="tools.skills_sync"):
                index = optional._optional_skill_index()
        assert index["foo"][1] == "mlops/training/foo"
        assert index["foo-data"][1] == "data/foo"
        assert index["foo-mlops"][1] == "mlops/training/foo"
        assert "collides" in caplog.text
        assert "data/foo" in caplog.text and "mlops/training/foo" in caplog.text

    def test_backfill_warns_when_a_lock_name_belongs_to_another_tree(self, tmp_path, caplog):
        skills_dir = tmp_path / "skills"
        skill_dir = _write_skill(skills_dir, "mlops/training/foo", "foo-mlops")
        optional_dir = tmp_path / "optional-skills"
        _write_skill(optional_dir / "data", "foo", "foo-data")
        _write_skill(optional_dir, "mlops/training/foo", "foo-mlops")
        lock = skills_dir / ".hub" / "lock.json"
        lock.parent.mkdir(parents=True)
        lock.write_text(json.dumps({"version": 1, "installed": {
            "foo": {"install_path": "data/foo", "source": "official"}}}), encoding="utf-8")
        with ExitStack() as stack:
            stack.enter_context(patch("tools.skills_sync._get_optional_dir", return_value=optional_dir))
            stack.enter_context(patch("tools.skills_sync.SKILLS_DIR", skills_dir))
            with caplog.at_level(logging.WARNING, logger="tools.skills_sync"):
                backfilled = optional._backfill_optional_provenance(quiet=True)
        assert backfilled == []
        assert skill_dir.is_dir()
        assert "already belongs to data/foo" in caplog.text
        assert json.loads(lock.read_text(encoding="utf-8"))["installed"]["foo"]["install_path"] == "data/foo"


class TestRestoreBackupUniqueness:
    def test_a_taken_backup_name_gets_a_suffix(self, tmp_path, monkeypatch):
        class FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)

        monkeypatch.setattr(optional, "datetime", FrozenDatetime)
        skills_dir = tmp_path / "skills"
        _write_skill(skills_dir, "data/foo", "foo", body="local edit\n")
        optional_dir = tmp_path / "optional-skills"
        _write_skill(optional_dir, "data/foo", "foo", body="official\n")
        taken = skills_dir / ".restore-backups" / "official-optional-20260102-030405-123456"
        taken.mkdir(parents=True)
        with ExitStack() as stack:
            stack.enter_context(patch("tools.skills_sync._get_optional_dir", return_value=optional_dir))
            stack.enter_context(patch("tools.skills_sync.SKILLS_DIR", skills_dir))
            result = optional.restore_official_optional_skill("foo", restore=True)
        backup = Path(result["backup_dir"])
        assert result["ok"] and result["restored"] == ["foo"]
        assert backup != taken and backup.is_dir()
        assert backup.name == f"official-optional-20260102-030405-123456-{os.getpid()}-1"
        assert (backup / "data/foo/SKILL.md").read_text(encoding="utf-8").endswith("local edit\n")
