"""#180121 repro: local execute_code subprocesses must see the turn's HERMES_SESSION_* metadata."""
import contextlib
import json
import os
import subprocess
import sys
from unittest.mock import patch

import pytest

from gateway import session_context
from tools.code_execution_tool import execute_code
from tools.code_kernel import shutdown_all_kernels

DUMP = """
import json, os, subprocess, sys
print(subprocess.run([sys.executable, "-c", "import json, os; print(json.dumps({k: v for k, v in os.environ.items() if k.startswith('HERMES_SESSION_')}))"], capture_output=True, text=True, check=True).stdout)
"""


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.setenv("TERMINAL_ENV", "local")
    monkeypatch.setattr(session_context, "_session_context_engaged", False)
    session_context.reset_session_vars()
    shutdown_all_kernels()
    yield
    session_context.reset_session_vars()
    shutdown_all_kernels()


@contextlib.contextmanager
def _conversation():
    with patch("tools.code_execution_tool._load_config", return_value={"mode": "strict", "timeout": 20}), \
            patch("approval.gate.check_execute_code_guard", return_value={"approved": True}), \
            patch("tools.code_kernel._resolve_owner", return_value="session-env-test"):
        yield


def test_local_execute_code_subprocess_inherits_session_metadata():
    session_context.set_session_vars(
        platform="slack", chat_id="C01234567", thread_id="1700000000.000100",
        message_id="1700000000.000200", user_id="U01111111", actor_id="U01111111",
        session_key="agent:main:slack:C01234567", session_id="session-1",
    )
    with _conversation():
        result = json.loads(execute_code(DUMP, task_id="session-env-test"))
    assert result["status"] == "success", result
    env = json.loads(result["output"])
    assert env["HERMES_SESSION_PLATFORM"] == "slack", env
    assert env["HERMES_SESSION_ACTOR_ID"] == "U01111111", env
