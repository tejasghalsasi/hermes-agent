"""A corrupt settled-result row reads as storage_unavailable, not a raw JSONDecodeError (#175635)."""

import pytest

from persistence.core.errors import AuthorityRefusal
from persistence.sqlite.conversation._store.terminal import load_result


def test_load_result_roundtrips_a_result_object():
    assert load_result('{"result": {"final_response": "hi"}}') == {"result": {"final_response": "hi"}}


def test_load_result_corrupt_row_is_storage_unavailable():
    with pytest.raises(AuthorityRefusal) as exc:
        load_result("{bad")
    assert exc.value.reason == "storage_unavailable"


def test_load_result_non_object_row_is_storage_unavailable():
    with pytest.raises(AuthorityRefusal) as exc:
        load_result("[1,2]")
    assert exc.value.reason == "storage_unavailable"
