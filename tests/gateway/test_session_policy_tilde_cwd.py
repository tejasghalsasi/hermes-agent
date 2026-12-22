"""A home-relative (``~/x``) session cwd is expanded before the absolute-path contract (#174589).

A project's ``primary_path`` in projects.db can be stored as ``~/x`` and shipped to clients verbatim;
the mobile app sends it as ``session.create`` cwd, where ``Path('~/x').is_absolute()`` is False and the
request was refused. The policy expands ``~`` against the gateway's home, as the Desktop picker
(gateway.local_desktop_ui._move_workspace) and terminal.cwd already do.
"""
import json

import pytest

from gateway.session_policy import build_policy
from persistence.core.errors import AuthorityRefusal


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home directory os.path.expanduser resolves ``~`` to (HOME on POSIX, USERPROFILE on Windows)."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    project = tmp_path / 'model_router'
    project.mkdir()
    return tmp_path, project


def test_tilde_cwd_is_expanded_into_the_frozen_policy(home):
    _, project = home
    policy = build_policy({'source': 'tool', 'cwd': '~/model_router'}, {})
    assert policy.cwd == str(project)
    assert json.loads(policy.terminal_json)['TERMINAL_CWD'] == str(project)


def test_tilde_cwd_honored_when_the_client_inherited_it(home):
    _, project = home
    policy = build_policy({'source': 'tool', 'cwd': '~/model_router', 'cwd_explicit': False}, {})
    assert policy.cwd == str(project)


def test_tilde_cwd_must_still_be_an_existing_directory(home):
    with pytest.raises(AuthorityRefusal, match='invalid_params') as caught:
        build_policy({'source': 'tool', 'cwd': '~/no-such-project-dir'}, {})
    assert caught.value.field == 'cwd'


@pytest.mark.parametrize('cwd', ['relative/path', '~no-such-user-xyz/proj'])
def test_non_absolute_cwd_is_still_refused(home, cwd):
    with pytest.raises(AuthorityRefusal, match='invalid_params') as caught:
        build_policy({'source': 'tool', 'cwd': cwd}, {})
    assert caught.value.field == 'cwd'


def test_the_echoed_request_keeps_the_spelling_the_client_sent(home):
    policy = build_policy({'source': 'tool', 'cwd': '~/model_router'}, {})
    assert json.loads(policy.request_json)['cwd'] == '~/model_router'
