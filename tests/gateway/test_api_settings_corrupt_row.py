"""The API turn settings reader tolerates a corrupt or non-object state_meta row (#175636)."""

from types import SimpleNamespace

from gateway import session_api_turn


class _Meta:
    def __init__(self, value):
        self.value = value

    def get(self, key):
        return self.value


def _authority(value):
    return SimpleNamespace(state_meta=_Meta(value))


def _ref():
    return SimpleNamespace(session_id="api-settings-test")


def test_api_settings_reads_a_settings_object(monkeypatch):
    monkeypatch.setattr(session_api_turn, "authority_persistence",
                        lambda authority: authority)
    assert session_api_turn.api_settings(_authority('{"session_history_delivery":"full"}'), _ref()) == {
        "session_history_delivery": "full"}


def test_api_settings_corrupt_row_falls_back_to_empty(monkeypatch):
    monkeypatch.setattr(session_api_turn, "authority_persistence",
                        lambda authority: authority)
    assert session_api_turn.api_settings(_authority("{bad"), _ref()) == {}


def test_api_settings_non_object_row_falls_back_to_empty(monkeypatch):
    monkeypatch.setattr(session_api_turn, "authority_persistence",
                        lambda authority: authority)
    assert session_api_turn.api_settings(_authority("[1,2]"), _ref()) == {}
