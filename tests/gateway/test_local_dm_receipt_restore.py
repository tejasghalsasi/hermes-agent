"""A stored ``local/local`` Desktop local-DM receipt resolves its platform from its creation
surface instead of refusing forever (#181577)."""
import json
from dataclasses import asdict

import pytest

from gateway.session_policy import build_policy, restore_policy
from persistence.core.errors import AuthorityRefusal


def _receipt(tmp_path, source):
    return asdict(build_policy({'source': source, 'cwd': str(tmp_path), 'model': 'fixture-model'}, {}))


@pytest.mark.parametrize('source, platform', [
    ('cli', 'cli'), ('tui', 'tui'), ('gui', 'desktop'), ('acp', 'acp'),
])
def test_local_local_receipt_adopts_platform_from_creation_request(tmp_path, source, platform):
    stored = {**_receipt(tmp_path, source), 'source': 'local', 'platform': 'local'}
    restored = restore_policy(stored)
    assert (restored.source, restored.platform) == (source, platform)


def test_local_local_receipt_adopts_platform_from_created_source_when_request_lost(tmp_path):
    stored = {**_receipt(tmp_path, 'gui'), 'source': 'local', 'platform': 'local',
              'request_json': json.dumps({'cwd': str(tmp_path)})}
    with pytest.raises(AuthorityRefusal) as refused:
        restore_policy(stored)
    assert refused.value.field == 'source'
    assert 'local/local is not a known surface pair' in refused.value.detail

    restored = restore_policy(stored, created_source='desktop')
    assert (restored.source, restored.platform) == ('gui', 'desktop')
