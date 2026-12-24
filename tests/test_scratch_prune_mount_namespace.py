"""#175668: a process names its cwd in its own mount namespace. A sandbox that puts a private
tmpfs over the scratch dir spells an entry this host never had, and looking that text up on
the host mistook it for a deleted entry, so the prune TERMed a live job. _cwd_is_here follows
/proc/<pid>/cwd to the directory itself instead of trusting the text."""

import os
import stat
import types

import psutil
import pytest

import hermes_constants_scratch as scratch

needs_proc = pytest.mark.skipif(not scratch._HAS_PROC, reason="needs Linux /proc")


@needs_proc
def test_cwd_is_here_accepts_the_same_directory_and_rejects_another(tmp_path, monkeypatch):
    root = tmp_path / "scratch"
    entry, elsewhere = root / "job-a", tmp_path / "elsewhere"
    entry.mkdir(parents=True)
    elsewhere.mkdir()
    monkeypatch.chdir(entry)
    assert scratch._cwd_is_here(os.getpid(), str(entry), str(root)) is True
    assert scratch._cwd_is_here(os.getpid(), str(elsewhere), str(root)) is False


@needs_proc
def test_cwd_is_here_deleted_cwd_counts_only_on_the_scratch_filesystem(tmp_path, monkeypatch):
    root = tmp_path / "scratch"
    root.mkdir()
    link = "/proc/123456/cwd"
    real_stat = os.stat
    monkeypatch.setattr(scratch.os, "readlink", lambda p, *a, **k: str(root / "gone") + " (deleted)")
    monkeypatch.setattr(scratch.os, "stat",
                        lambda p, *a, **k: real_stat(root) if os.fspath(p) == link else real_stat(p, *a, **k))
    assert scratch._cwd_is_here(123456, str(root / "gone"), str(root)) is True
    foreign_dev = real_stat(root).st_dev + 1
    foreign = os.stat_result((stat.S_IFDIR | 0o755, 2, foreign_dev, 1, os.getuid(), os.getgid(), 4096, 0, 0, 0))
    monkeypatch.setattr(scratch.os, "stat",
                        lambda p, *a, **k: foreign if os.fspath(p) == link else real_stat(p, *a, **k))
    assert scratch._cwd_is_here(123456, str(root / "gone"), str(root)) is False


@needs_proc
def test_cwd_is_here_is_false_when_the_proc_link_is_unreadable(tmp_path, monkeypatch):
    root = tmp_path / "scratch"
    root.mkdir()
    link = f"/proc/{os.getpid()}/cwd"
    real_stat = os.stat
    monkeypatch.chdir(root)

    def deny(p, *a, **k):
        if os.fspath(p) == link:
            raise ProcessLookupError("process gone")
        return real_stat(p, *a, **k)

    monkeypatch.setattr(scratch.os, "stat", deny)
    assert scratch._cwd_is_here(os.getpid(), str(root), str(root)) is False


class _SandboxedProcess:
    """A live process whose cwd text names a directory of its own private tmpfs: the host
    has the same path as an idle entry, but it is another directory."""

    pid = 424242

    def __init__(self, cwd: str):
        self._cwd = cwd
        self.signals: list[str] = []

    def uids(self):
        return types.SimpleNamespace(real=os.getuid())

    def cwd(self):
        return self._cwd

    def name(self):
        return "sleep"

    def parents(self):
        return []

    def terminate(self):
        self.signals.append("TERM")

    def kill(self):
        self.signals.append("KILL")

    def wait(self, timeout=None):
        return 0

    def is_running(self):
        return False

    def status(self):
        return psutil.STATUS_ZOMBIE


@needs_proc
def test_reap_skips_a_sandbox_process_whose_private_tmpfs_spells_an_idle_entry(tmp_path, monkeypatch):
    root = tmp_path / "scratch"
    entry = root / "job-b"
    entry.mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    proc = _SandboxedProcess(str(entry))
    monkeypatch.setattr(psutil, "process_iter", lambda *a, **k: iter([proc]))
    real_stat, real_readlink = os.stat, os.readlink
    link = f"/proc/{proc.pid}/cwd"
    foreign = real_stat(elsewhere)
    monkeypatch.setattr(scratch.os, "stat",
                        lambda p, *a, **k: foreign if os.fspath(p) == link else real_stat(p, *a, **k))
    monkeypatch.setattr(scratch.os, "readlink",
                        lambda p, *a, **k: str(entry) if os.fspath(p) == link else real_readlink(p, *a, **k))

    assert scratch.reap_processes_rooted_in(root, [entry]) == 0
    assert proc.signals == []
    assert entry.exists()
