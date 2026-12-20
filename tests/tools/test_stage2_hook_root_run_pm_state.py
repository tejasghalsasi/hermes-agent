"""Regression tests for root-run PM state repair in Docker stage2 (#161960).

A root-run Hermes command against the container volume (``docker exec`` with
``HERMES_DOCKER_EXEC_AS_ROOT=1``, ``docker run --entrypoint``) leaves PM state root-owned:
``cache/`` itself (0700), ``cache/partials``, ``tools/`` (the writable store when the image's
manifest is present), ``environments/`` (side environments) and ``logs/update_receipts``.

Runs the checked-in stage2 block with ``chown`` stubbed and the ownership probe answering
"non-hermes-owned" for every existing target, so the real pre-scan/loop blocks are exercised
without needing a ``hermes`` account. ``cache/`` and ``logs/`` themselves may only be chowned
non-recursively: their contents include non-PM and host bind-mounted files (#19788).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STAGE2_HOOK = REPO_ROOT / "docker" / "stage2-hook.sh"


@pytest.fixture(scope="module")
def stage2_text() -> str:
    if not STAGE2_HOOK.exists():
        pytest.skip("docker/stage2-hook.sh not present in this checkout")
    return STAGE2_HOOK.read_text()


def _ownership_helpers(text: str) -> str:
    start = text.index("path_has_symlink_component() {")
    end = text.index("\n\nneeds_chown=false", start)
    return text[start:end]


def _pm_state_block(text: str) -> str:
    start = text.index("# Trees the uid-hermes runtime must write")
    end = text.index("# Reset ownership of hermes-owned top-level state files", start)
    return text[start:end]


def _run_stage2_block(
    stage2_text: str,
    home: Path,
    install_dir: Path,
    log_path: Path,
) -> subprocess.CompletedProcess[str]:
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("sh not available")
    script = (
        "set -eu\n"
        f'HERMES_HOME="{home}"\n'
        f'INSTALL_DIR="{install_dir}"\n'
        f"{_ownership_helpers(stage2_text)}\n"
        # tree_has_non_hermes_owner probes with find(1); report every existing target as
        # non-hermes-owned (the test environment has no `hermes` account), and delegate any
        # other find call to the real binary.
        "find() {\n"
        '    for arg in "$@"; do\n'
        '        if [ "$arg" = "-print" ]; then\n'
        '            printf "%s\\n" "$1"\n'
        "            return 0\n"
        "        fi\n"
        "    done\n"
        '    command find "$@"\n'
        "}\n"
        f'chown() {{ printf "%s\\n" "$*" >> "{log_path}"; }}\n'
        f"{_pm_state_block(stage2_text)}\n"
    )
    return subprocess.run(
        [shell, "-c", script], capture_output=True, text=True, timeout=30, check=False
    )


def _chown_calls(log_path: Path) -> list[str]:
    return log_path.read_text().splitlines() if log_path.exists() else []


def _home_and_install(tmp_path: Path) -> tuple[Path, Path]:
    home = tmp_path / "home"
    install_dir = tmp_path / "install"
    home.mkdir()
    install_dir.mkdir()
    return home, install_dir


def test_cache_parent_chowned_non_recursively_and_pm_subtrees_recursively(
    stage2_text: str, tmp_path: Path
) -> None:
    """A 0700 root-owned cache/ must become traversable, but its non-PM contents keep their
    owner; cache/uv and cache/partials are repaired recursively."""
    home, install_dir = _home_and_install(tmp_path)
    (home / "cache" / "documents").mkdir(parents=True)
    (home / "cache" / "documents" / "terminal.txt").write_text("keep")
    (home / "cache" / "uv").mkdir()
    (home / "cache" / "uv" / ".lock").write_text("")
    (home / "cache" / "partials").mkdir()
    (home / "cache" / "partials" / "x.lock").write_text("")
    log_path = tmp_path / "chown.log"

    proc = _run_stage2_block(stage2_text, home, install_dir, log_path)

    assert proc.returncode == 0, proc.stderr
    calls = _chown_calls(log_path)
    assert f"hermes:hermes {home / 'cache'}" in calls
    assert f"-R hermes:hermes {home / 'cache'}" not in calls, "cache/ must never be chowned recursively"
    assert not any("documents" in call for call in calls), "non-PM cache content must keep its owner"
    assert f"-R hermes:hermes {home / 'cache' / 'uv'}" in calls
    assert f"-R hermes:hermes {home / 'cache' / 'partials'}" in calls


def test_cache_partials_repaired_recursively(stage2_text: str, tmp_path: Path) -> None:
    home, install_dir = _home_and_install(tmp_path)
    (home / "cache" / "partials").mkdir(parents=True)
    (home / "cache" / "partials" / "x.lock").write_text("")
    log_path = tmp_path / "chown.log"

    proc = _run_stage2_block(stage2_text, home, install_dir, log_path)

    assert proc.returncode == 0, proc.stderr
    assert f"-R hermes:hermes {home / 'cache' / 'partials'}" in _chown_calls(log_path)


def test_pm_side_environment_store_repaired_recursively(
    stage2_text: str, tmp_path: Path
) -> None:
    home, install_dir = _home_and_install(tmp_path)
    (home / "environments" / "demo" / "venv" / "bin").mkdir(parents=True)
    (home / "environments" / "demo" / "venv" / "bin" / "python").write_text("")
    log_path = tmp_path / "chown.log"

    proc = _run_stage2_block(stage2_text, home, install_dir, log_path)

    assert proc.returncode == 0, proc.stderr
    assert f"-R hermes:hermes {home / 'environments'}" in _chown_calls(log_path)


def test_tools_repaired_when_sealed_store_manifest_exists(
    stage2_text: str, tmp_path: Path
) -> None:
    """pm.paths.writable_store_root() is $HERMES_HOME/tools in the image because
    /opt/hermes/manifest.json exists beside the sealed store."""
    home, install_dir = _home_and_install(tmp_path)
    (install_dir / "manifest.json").write_text("{}\n")
    (home / "tools" / "bin").mkdir(parents=True)
    (home / "tools" / "bin" / "tool").write_text("")
    log_path = tmp_path / "chown.log"

    proc = _run_stage2_block(stage2_text, home, install_dir, log_path)

    assert proc.returncode == 0, proc.stderr
    assert f"-R hermes:hermes {home / 'tools'}" in _chown_calls(log_path)


def test_tools_untouched_without_manifest(stage2_text: str, tmp_path: Path) -> None:
    """Without a manifest the writable store is store_root() (the immutable install tree),
    not $HERMES_HOME/tools, so stage2 must leave $HERMES_HOME/tools alone."""
    home, install_dir = _home_and_install(tmp_path)
    (home / "tools").mkdir()
    log_path = tmp_path / "chown.log"

    proc = _run_stage2_block(stage2_text, home, install_dir, log_path)

    assert proc.returncode == 0, proc.stderr
    assert not any("tools" in call for call in _chown_calls(log_path))


def test_logs_parent_and_update_receipts_repaired_without_following_symlinks(
    stage2_text: str, tmp_path: Path
) -> None:
    home, install_dir = _home_and_install(tmp_path)
    receipts = home / "logs" / "update_receipts"
    receipts.mkdir(parents=True)
    (receipts / "latest.json").write_text("{}")
    (receipts / "pm_abc.json").write_text("{}")
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    (receipts / "linked.json").symlink_to(outside)
    log_path = tmp_path / "chown.log"

    proc = _run_stage2_block(stage2_text, home, install_dir, log_path)

    assert proc.returncode == 0, proc.stderr
    calls = _chown_calls(log_path)
    assert f"hermes:hermes {home / 'logs'}" in calls
    assert f"hermes:hermes {receipts}" in calls
    assert f"-R hermes:hermes {receipts}" not in calls
    assert f"hermes:hermes {receipts / 'latest.json'}" in calls
    assert f"hermes:hermes {receipts / 'pm_abc.json'}" in calls
    assert not any("linked.json" in call or str(outside) in call for call in calls)


def test_symlinked_cache_and_update_receipts_are_refused(
    stage2_text: str, tmp_path: Path
) -> None:
    home, install_dir = _home_and_install(tmp_path)
    outside_cache = tmp_path / "outside-cache"
    outside_cache.mkdir()
    (outside_cache / "keep.txt").write_text("host")
    try:
        (home / "cache").symlink_to(outside_cache, target_is_directory=True)
    except (NotImplementedError, OSError):
        pytest.skip("directory symlinks are not available on this platform")
    logs = home / "logs"
    logs.mkdir()
    outside_receipts = tmp_path / "outside-receipts"
    outside_receipts.mkdir()
    (outside_receipts / "latest.json").write_text("{}")
    (logs / "update_receipts").symlink_to(outside_receipts, target_is_directory=True)
    log_path = tmp_path / "chown.log"

    proc = _run_stage2_block(stage2_text, home, install_dir, log_path)

    assert proc.returncode == 0, proc.stderr
    assert f"refusing chown through symlinked path {home / 'cache'}" in proc.stdout
    assert f"refusing chown through symlinked path {logs / 'update_receipts'}" in proc.stdout
    calls = _chown_calls(log_path)
    cache_target = str(home / "cache")
    assert not any(
        call.endswith(f" {cache_target}") or f" {cache_target}/" in call for call in calls
    ), "must not chown through cache symlink"
    assert not any(str(outside_cache) in call for call in calls), (
        "must not chown the cache symlink target"
    )
    receipts_target = str(logs / "update_receipts")
    assert not any(receipts_target in call for call in calls), (
        "must not chown through update_receipts symlink"
    )
    assert not any(str(outside_receipts) in call for call in calls), (
        "must not chown the update_receipts symlink target"
    )
