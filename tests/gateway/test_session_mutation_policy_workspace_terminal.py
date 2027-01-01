"""A corrupt frozen terminal policy must be an AuthorityRefusal from workspace preparation,
not a raw JSONDecodeError/AttributeError from workspace_terminal()."""
import asyncio
from types import SimpleNamespace

import pytest

from gateway.session_mutation_policy import prepare_workspace, workspace_terminal
from persistence.core.errors import AuthorityRefusal


@pytest.mark.parametrize('bad', ['{bad', '[]', '"local"', 'null', None])
def test_workspace_terminal_refuses_corrupt_or_non_object_terminal_json(bad):
    policy = SimpleNamespace(terminal_json=bad, source='gui', cwd='/tmp')
    with pytest.raises(AuthorityRefusal) as refused:
        workspace_terminal(policy, '/tmp', '/tmp')
    assert refused.value.reason == 'invalid_params'
    assert refused.value.field == 'terminal_json'


def test_prepare_workspace_refuses_corrupt_policy_passed_restore(tmp_path, monkeypatch):
    """The helper-boundary refusal also holds when a caller reaches prepare_workspace with an
    already-restored policy whose terminal_json is corrupt (the issue's post-restore shape)."""
    policy = SimpleNamespace(terminal_json='{bad', source='gui', cwd=str(tmp_path))
    monkeypatch.setattr('gateway.session_policy.restore_policy', lambda data: policy)
    monkeypatch.setattr(
        'gateway.session_persistence.authority_persistence',
        lambda authority: SimpleNamespace(scope=SimpleNamespace(profile_dir=str(tmp_path))),
    )
    prepared = {'snapshot': {'receipt': {'policy': {}, 'session_id': 'sid'}}}
    authority = SimpleNamespace(profile_id=str(tmp_path))

    with pytest.raises(AuthorityRefusal) as refused:
        asyncio.run(prepare_workspace(authority, None, {'cwd': str(tmp_path)}, prepared))
    assert refused.value.reason == 'invalid_params'
    assert refused.value.field == 'terminal_json'
