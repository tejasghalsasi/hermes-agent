"""A forked child keeps a usable provider-plugin snapshot after its parent exits (#157742)."""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import os
import select
import sys
import time
import types
import uuid
from pathlib import Path

import pytest


def _waitpid(pid: int, timeout: float = 30.0) -> int:
    deadline = time.monotonic() + timeout
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return status
        if time.monotonic() > deadline:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            raise AssertionError("forked child did not exit in time")
        time.sleep(0.01)


@pytest.fixture
def loader(tmp_path, monkeypatch):
    """The loader with no root yet. Its exit hooks are captured rather than registered (only this module's),
    and run at teardown in atexit's order, so no owner lock or root outlives the test."""
    import providers.plugin_reload as module

    hooks = []
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(module, "_snapshot_root", None)
    monkeypatch.setattr(module, "atexit", types.SimpleNamespace(register=lambda fn, *args: hooks.append((fn, args))))
    yield module, hooks
    for fn, args in reversed(hooks):
        fn(*args)


def _write_plugin(plugin: Path) -> None:
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_text("MARKER = 'loaded'\n", encoding="utf-8")
    (plugin / "lazy.py").write_text("VALUE = 'lazy-ok'\n", encoding="utf-8")


@pytest.mark.platforms("posix")  # os.fork
def test_a_forked_child_keeps_its_snapshot_after_the_parent_exits(loader, tmp_path):
    reload, hooks = loader
    plugin = tmp_path / "home" / "plugins" / "snapshot-demo"
    _write_plugin(plugin)
    pkg_name = f"snapshot_demo_{uuid.uuid4().hex[:8]}"
    package_dir = reload._snapshot(plugin, pkg_name)
    root = reload._snapshot_root
    assert root is not None and package_dir.is_dir()

    spec = importlib.util.spec_from_file_location(
        pkg_name, package_dir / "__init__.py", submodule_search_locations=[str(package_dir)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = module
    spec.loader.exec_module(module)
    assert pkg_name + ".lazy" not in sys.modules

    started_r, started_w = os.pipe()
    ready_r, ready_w = os.pipe()
    result_r, result_w = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the child
        os.close(started_r)
        os.close(ready_w)
        os.close(result_r)
        try:
            os.write(started_w, b"s")
            # Wait for the parent to run its exit cleanup before using the snapshot it loaded for us.
            os.read(ready_r, 1)
            package = sys.modules[pkg_name]
            paths = [str(p) for p in package.__path__]
            try:
                value = importlib.import_module(pkg_name + ".lazy").VALUE
            except Exception as exc:
                value = f"{type(exc).__name__}: {exc}"
            payload = json.dumps({
                "root_exists": root.is_dir(),
                "package_exists": bool(paths) and Path(paths[0]).is_dir(),
                "lazy": value,
            })
            os.write(result_w, payload.encode("utf-8"))
        finally:
            for fn, args in reversed(hooks):  # the inherited parent hook is a no-op in the child
                fn(*args)
            os._exit(0)

    os.close(started_w)
    os.close(ready_r)
    os.close(result_w)
    observed = None
    try:
        assert os.read(started_r, 1) == b"s"
        (release, args), = hooks
        release(*args)  # what the parent's normal exit runs
        os.write(ready_w, b"x")
        ready, _, _ = select.select([result_r], [], [], 30)
        assert ready, "forked child did not report back in time"
        raw = b""
        while True:
            chunk = os.read(result_r, 4096)
            if not chunk:
                break
            raw += chunk
            with contextlib.suppress(json.JSONDecodeError):
                observed = json.loads(raw)
                break
        assert observed is not None, raw
        status = _waitpid(pid)
        assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    finally:
        os.close(started_r)
        os.close(ready_w)
        os.close(result_r)
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 9)
            os.waitpid(pid, 0)

    assert observed == {"root_exists": True, "package_exists": True, "lazy": "lazy-ok"}, observed
    # Once the child is gone the root has no user left; the next process's sweep reclaims it.
    assert root.is_dir()
    reload._new_root()
    assert not root.exists()
