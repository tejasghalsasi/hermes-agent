"""#181085: quoted Python strings inside a ``python3 - <<'EOF'`` heredoc are data, not commands.

The hardline floor reads every heredoc body as text (what can later execute a file a heredoc wrote is
unbounded, #155467), so a body line is scanned as shell words. That is only safe where the shell could
read it as a command: ``(`` opens a subshell at a command position (``(reboot)``, ``true && (reboot)``,
``cat <(reboot)``, ``if (reboot)``), but ``open("Shutdown Schedule.xlsx")``, ``label = ("Shutdown",
"Active")`` and ``print("halt production")`` are syntax errors to bash — their ``(`` is a call,
assignment or argument paren and the quoted string after it is data. ``_iter_shell_command_starts``
used to mark every unquoted ``(`` as a command start, then the dequoted "command word" re-read
``Shutdown`` / ``halt`` at a fresh ``_POWER_CMDPOS`` anchor and hit ``system shutdown/reboot``.
"""
import pytest

from approval.detection.patterns import detect_hardline_command


def _python_heredoc(body: str) -> str:
    return "python3 - <<'EOF'\n" + body + "\nEOF"


_QUOTED_STRINGS_IN_PYTHON_HEREDOC = [
    'open("Shutdown Schedule.xlsx")',
    'label = ("Shutdown", "Active")',
    'print("halt production")',
    'print("reboot the board after the flash")',
    'rows = ["poweroff", "halt"]',
]


_CONTROLS_NOT_HARDLINE = [
    'print("plant shutdown window")',
    'path = "/tmp/Shutdown Schedule 2027.xlsx"',
]


# The same paren bug reached the rm rules: `open("rm -rf / ")` is a string, not a root wipe.
_QUOTED_RM_STRINGS_IN_PYTHON_HEREDOC = [
    'open("rm -rf / ")',
    'print("rm -rf /etc")',
]


_STILL_HARDLINE = [
    "reboot",
    "shutdown -h now",
    "sudo reboot",
    "ls; reboot",
    "true && (reboot)",
    "(reboot)",
    "( reboot )",
    "(shutdown -h now)",
    "(sudo reboot)",
    '("reboot")',
    "if (reboot); then :; fi",
    "time (reboot)",
    "cat <(reboot)",
    "diff <(shutdown now) x",
    "echo hi | (reboot)",
    "bash <<'EOF'\nreboot\nEOF",
]


@pytest.mark.parametrize("body", _QUOTED_STRINGS_IN_PYTHON_HEREDOC)
def test_python_heredoc_quoted_shutdown_strings_stay_off_the_floor(body):
    command = _python_heredoc(body)
    assert detect_hardline_command(command) == (False, None), command


@pytest.mark.parametrize("body", _CONTROLS_NOT_HARDLINE)
def test_python_heredoc_controls_stay_off_the_floor(body):
    assert detect_hardline_command(_python_heredoc(body)) == (False, None)


@pytest.mark.parametrize("body", _QUOTED_RM_STRINGS_IN_PYTHON_HEREDOC)
def test_python_heredoc_quoted_rm_strings_stay_off_the_floor(body):
    assert detect_hardline_command(_python_heredoc(body)) == (False, None), body


@pytest.mark.parametrize("command", _STILL_HARDLINE)
def test_real_shutdown_commands_stay_hardline(command):
    assert detect_hardline_command(command)[0] is True, command
