"""The code-kernel RPC socket must survive a scratch dir that cannot host AF_UNIX.

A Docker Desktop host bind mount (virtiofs/9p) can answer EINVAL from bind()/chmod even when
the path is short enough for ``socket_safe_tmpdir()``'s length check, failing ``execute_code``
with ``OSError: [Errno 22] Invalid argument`` (#165092).  The kernel falls back to /tmp for
that socket when the chosen root refuses it.
"""

import errno
import os
import shutil
import stat
import tempfile
from types import SimpleNamespace

import pytest

from tools import code_kernel as ck


@pytest.fixture
def _kernel():
    return SimpleNamespace(sock_path=None, server_sock=None)


@pytest.fixture
def _short_scratch():
    # AF_UNIX sun_path is 108 bytes on Linux: a real short scratch dir keeps the candidate
    # bindable so the test exercises the chmod refusal, not a path-length refusal.
    path = tempfile.mkdtemp(prefix="cks-", dir="/tmp")
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def _cleanup(kernel):
    sock = getattr(kernel, "server_sock", None)
    if sock is not None:
        sock.close()
    if getattr(kernel, "sock_path", None):
        try:
            os.unlink(kernel.sock_path)
        except OSError:
            pass


def test_bind_rpc_socket_falls_back_when_scratch_refuses_chmod(monkeypatch, _short_scratch, _kernel):
    scratch = _short_scratch
    monkeypatch.setattr("hermes_constants.socket_safe_tmpdir", lambda: scratch)

    real_chmod = os.chmod

    def fake_chmod(path, mode, *args, **kwargs):
        if str(path).startswith(scratch):
            raise OSError(errno.EINVAL, "Invalid argument", str(path))
        return real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(ck.os, "chmod", fake_chmod)
    try:
        endpoint = ck._bind_rpc_socket(_kernel)
        assert endpoint.startswith("/tmp/"), endpoint
        assert _kernel.sock_path == endpoint
        assert os.path.exists(endpoint)
        assert stat.S_IMODE(os.stat(endpoint).st_mode) == 0o600
    finally:
        _cleanup(_kernel)


def test_bind_rpc_socket_uses_scratch_when_it_can_host_the_socket(monkeypatch, _short_scratch, _kernel):
    monkeypatch.setattr("hermes_constants.socket_safe_tmpdir", lambda: _short_scratch)
    try:
        endpoint = ck._bind_rpc_socket(_kernel)
        assert os.path.dirname(endpoint) == _short_scratch
        assert os.path.exists(endpoint)
    finally:
        _cleanup(_kernel)
