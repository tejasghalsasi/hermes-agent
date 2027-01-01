"""Hermes config/env in-place edit guard: cd-relative operands are caught and program/prose or
backup operands are not false positives."""
import pytest

from approval.detection.patterns import detect_dangerous_command, detect_hardline_command


@pytest.mark.parametrize("command", [
    "cd ~/.hermes && sed -i 's/a/b/' config.yaml",
    "cd ~/.hermes && sed -i 's/a/b/' .env",
    "cd ~/.hermes; sed -i 's/a/b/' config.yaml",
    'cd "$HOME/.hermes" && sed -i \'s/a/b/\' .env',
    "cd ~/.hermes/profiles/work && sed --in-place 's/a/b/' config.yaml",
    "cd ~/.hermes && perl -pi -e 's/a/b/' .env",
    "cd ~/.hermes && ruby -i -pe 'gsub(/a/, \"b\")' config.yaml",
])
def test_cd_relative_in_place_edit_of_hermes_policy_is_dangerous(command):
    dangerous, key, _desc = detect_dangerous_command(command)
    assert dangerous is True, command
    assert key is not None and "in-place edit of Hermes config/env" in key
    assert detect_hardline_command(command) == (False, None)


def test_cd_elsewhere_or_no_cd_relative_config_is_safe():
    for command in (
        "cd /tmp && sed -i 's/a/b/' config.yaml",
        "sed -i 's/a/b/' config.yaml",
        "cd ~/.hermes && sed -i 's/a/b/' README.md",
    ):
        assert detect_dangerous_command(command)[0] is False, command


@pytest.mark.parametrize("command", [
    "sed -i 's|~/.hermes/config.yaml|config.yml|' README.md",
    "sed -i 's|~/.hermes/.env|REDACTED|' README.md",
    "sed -i 's/a/b/' ~/.hermes/config.yaml.bak",
    "sed -i 's/a/b/' ~/.hermes/.env.bak",
    "perl -pi script.pl ~/.hermes/config.yaml.bak",
])
def test_program_text_and_backup_operands_are_not_flagged(command):
    dangerous, key, desc = detect_dangerous_command(command)
    assert dangerous is False, (command, key, desc)


def test_absolute_policy_targets_still_flag():
    for command in (
        "sed -i 's/a/b/' ~/.hermes/config.yaml",
        "sed --in-place 's/a/b/' ~/.hermes/.env",
        "perl -pi -e 's/a/b/' ~/.hermes/config.yaml",
    ):
        assert detect_dangerous_command(command)[0] is True, command
