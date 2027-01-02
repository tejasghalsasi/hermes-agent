"""#167952: an unrelated machinery wake must not keep an expiring Bot chain alive past cooldown_seconds."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from gateway.bot_loop_guard import BotLoopGuardSettings


@pytest.fixture
def chain(monkeypatch):
    from agent import bot_chain

    monkeypatch.setattr(bot_chain, "_CHAINS", {})
    monkeypatch.setattr(bot_chain, "_settings", lambda: BotLoopGuardSettings(max_hops=4, cooldown_seconds=600))
    return bot_chain


def _agent():
    return SimpleNamespace(session_id="beta-chat", _turn_author=None)


def _turn(chain, agent, author=None, kind=None):
    agent._turn_author = author
    chain.on_turn_start(agent, author, kind, "")


def test_unrelated_machinery_wake_does_not_refresh_cooldown(chain, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(chain.time, "monotonic", lambda: now[0])
    beta = _agent()
    _turn(chain, beta, {"id": "bot:alpha", "name": "alpha", "is_bot": True, "hops": 4})
    assert chain.admit_send  # state created by the bot turn

    now[0] = 300.0
    _turn(chain, beta, kind="process_complete")  # an unrelated background command finished

    # The original 600s window from t=0 has expired; the wake at t=300 must not have extended it.
    now[0] = 601.0
    _turn(chain, beta, kind="internal_notification")  # stale sweep happens on turn start
    admission = chain.admit_send(beta, ["bot:gamma"], "fresh after cooldown")
    assert admission.refusal is None, admission.refusal
    assert admission.hop == 1
