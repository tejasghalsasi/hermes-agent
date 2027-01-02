"""#177931: paused_reply() must route through agent.i18n.t() like pause_command()."""
import pytest

from agent import estop
from agent import i18n as i18n_mod


@pytest.fixture
def hermes_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_LANGUAGE", raising=False)
    estop._logged_components.clear()
    i18n_mod.reset_language_cache()
    yield tmp_path
    i18n_mod.reset_language_cache()


def test_paused_reply_calls_t_with_pause_reply_and_reason_suffix(hermes_home, monkeypatch):
    estop.engage(reason="deploy window")
    calls = []

    def fake_t(key, **kwargs):
        calls.append((key, kwargs))
        if key == "gateway.pause.reason_suffix":
            return " [reason: deploy window]"
        if key == "gateway.pause.reply":
            return "PAUSED TRANSLATED{suffix}".format(**kwargs)
        return key

    monkeypatch.setattr(estop, "t", fake_t)

    notice = estop.paused_reply()

    assert notice == "PAUSED TRANSLATED [reason: deploy window]"
    assert calls[0] == ("gateway.pause.reason_suffix", {"reason": "deploy window"})
    assert calls[1] == ("gateway.pause.reply", {"suffix": " [reason: deploy window]"})


def test_paused_reply_is_localized_for_a_non_english_language(hermes_home, monkeypatch):
    estop.engage(reason="deploy window")
    monkeypatch.setenv("HERMES_LANGUAGE", "fr")
    i18n_mod.reset_language_cache()

    notice = estop.paused_reply()

    assert notice is not None
    assert "Hermes is paused" not in notice
    assert "deploy window" in notice
    assert "En pause" in notice
