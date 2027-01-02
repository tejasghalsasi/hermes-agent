"""#168237: rollback must verify a restored skill tree against its snapshot before deleting the previous copy."""
from __future__ import annotations

import shutil

import pytest

from tools import skill_manager_batch as batch


def _tree(root, name="jc-context"):
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text("original copy", encoding="utf-8")
    return directory


def test_incomplete_restore_fails_and_leaves_previous_target_and_snapshot(tmp_path, monkeypatch):
    directory = _tree(tmp_path)
    snap = tmp_path / "snapshot"
    shutil.copytree(directory, snap)
    (directory / "SKILL.md").write_text("batch-broken state", encoding="utf-8")
    claim = batch._provider_claim(directory)
    real_copytree = shutil.copytree

    def drop_a_file(src, dst, *a, **k):
        real_copytree(src, dst, *a, **k)
        (dst / "SKILL.md").unlink()  # async drive reports success while the file never materialized

    monkeypatch.setattr(batch.shutil, "copytree", drop_a_file)

    with pytest.raises(OSError, match="does not match|incomplete|unreadable"):
        batch._restore_existing(directory, claim, snap, external=None)

    assert (directory / "SKILL.md").read_text(encoding="utf-8") == "batch-broken state"
    assert (snap / "SKILL.md").read_text(encoding="utf-8") == "original copy"
    assert not list(tmp_path.glob(".*.rollback-*")), "failed staging must not leave a broken published copy"


def test_complete_restore_publishes_snapshot_and_cleans_up(tmp_path, monkeypatch):
    directory = _tree(tmp_path)
    snap = tmp_path / "snapshot"
    shutil.copytree(directory, snap)
    (directory / "SKILL.md").write_text("batch-broken state", encoding="utf-8")
    claim = batch._provider_claim(directory)

    assert batch._restore_existing(directory, claim, snap, external=None) is True
    assert (directory / "SKILL.md").read_text(encoding="utf-8") == "original copy"
    assert not list(tmp_path.glob(".*.rollback-*"))


def test_post_swap_verification_failure_restores_previous_copy_and_keeps_snapshot(tmp_path, monkeypatch):
    directory = _tree(tmp_path)
    snap = tmp_path / "snapshot"
    shutil.copytree(directory, snap)
    (directory / "SKILL.md").write_text("batch-broken state", encoding="utf-8")
    claim = batch._provider_claim(directory)
    calls = []
    real_verify = batch._verify_restored_tree

    def fail_after_swap(restored, snapshot):
        calls.append(restored)
        if len(calls) == 2:
            raise OSError("restored skill tree not durably materialized")
        real_verify(restored, snapshot)

    monkeypatch.setattr(batch, "_verify_restored_tree", fail_after_swap)

    with pytest.raises(OSError, match="not durably materialized"):
        batch._restore_existing(directory, claim, snap, external=None)

    assert (directory / "SKILL.md").read_text(encoding="utf-8") == "batch-broken state"
    assert (snap / "SKILL.md").read_text(encoding="utf-8") == "original copy"
    assert not list(tmp_path.glob(".*.rollback-*"))
