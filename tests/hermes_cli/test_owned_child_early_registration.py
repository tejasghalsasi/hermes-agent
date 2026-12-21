"""An owned child registers its process group before it runs its first instruction.

The owner-death supervisor only reaps groups it knows about. Registering after ``Popen`` returns
leaves a window: a process that exits right after starting a child (or is stalled before the
registration runs) leaves the child running on init. The child now writes its own ``register``
line to the supervisor from inside the fork, before ``exec``.
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from hermes_cli._subprocess_compat import pid_exists_stdlib
from tests.waiting import wait_until

pytestmark = [
    pytest.mark.platforms("posix"),  # the owner-death supervisor is POSIX
    pytest.mark.live_system_guard_bypass,
]

REPO = Path(__file__).resolve().parents[2]

_CHILD = textwrap.dedent('''
    import os, pathlib, subprocess, sys, threading, time
    from hermes_cli import process_identity

    mode, fake_git, marker = sys.argv[1:4]
    real_own = process_identity.own_process_groups

    def slow_own(pgids):
        # Stand in for a host stalled between Popen returning and the post-spawn registration.
        time.sleep(1.5)
        return real_own(pgids)

    process_identity.own_process_groups = slow_own

    def run():
        if mode == "probe":
            from hermes_cli._subprocess_compat import bounded_probe_run
            bounded_probe_run([fake_git], timeout=30, owned=True)
        else:
            process_identity.spawn_owned([fake_git], purpose="unit-test", stdin=subprocess.DEVNULL)

    threading.Thread(target=run, daemon=True).start()
    # Exit the moment the child has run its first line, before the delayed post-spawn call.
    from tests.waiting import wait_until
    wait_until(lambda: len(pathlib.Path(marker).read_text().split()) >= 2,
               timeout=30, what="the child and its helper to start")
    os._exit(0)
''')


@pytest.mark.parametrize("mode", ["probe", "spawn_owned"])
def test_child_registers_before_its_first_instruction(tmp_path, mode):
    marker = tmp_path / "pids"
    marker.write_text("")
    fake = tmp_path / "fake-child"
    fake.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        sleep 300 >/dev/null 2>&1 &
        echo $$ $! >> {marker}
        wait
    """))
    fake.chmod(0o755)
    home = tmp_path / "hermes-home"
    home.mkdir()
    env = {**os.environ, "HERMES_HOME": str(home), "PYTHONPATH": str(REPO)}
    pids: list[int] = []
    try:
        child = subprocess.run([sys.executable, "-c", _CHILD, mode, str(fake), str(marker)],
                               cwd=REPO, env=env, capture_output=True, text=True, timeout=60, check=False)
        pids = [int(p) for p in marker.read_text().split()]
        assert child.returncode == 0, child.stderr
        assert len(pids) == 2, f"the fake child never ran: {child.stderr}"
        wait_until(lambda: not any(map(pid_exists_stdlib, pids)), timeout=10,
                   what="an owned child and its helper to die with the host that never registered them")
    finally:
        for pid in pids:
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass
