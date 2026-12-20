"""Regression test: standalone gateway /model picker tap with the multiplex guard active.

Issue #173615: ``gateway/slash_commands_model.py`` resolved ``profile_home`` only when
``config.multiplex_profiles`` was truthy, while ``agent.secret_scope.get_secret`` fails closed on
the *process* flag ``is_multiplex_active()``.  On a standalone gateway (config flag off) whose
process guard was switched on (hosted-room activation / eager multi-profile hosting), the delayed
picker callback ran with no secret scope at all and raised ``UnscopedSecretError`` inside
credential resolution -> "Anthropic is not connected".

The picker callback must run inside a correct secret scope whenever the process guard is active,
resolving the picked (launch) profile's credentials.
"""

import types

import pytest

from agent import secret_scope
from agent.secret_scope import UnscopedSecretError, current_secret_scope, get_secret
from gateway.config import Platform
from gateway.platforms.event import MessageEvent, MessageType
from gateway.run import GatewayRunner
from gateway.session import SessionSource
from tui_gateway import launch_profile_policy


class _CapturingPickerAdapter:
    def __init__(self):
        self.captured_callback = None

    async def send_model_picker(self, *, on_model_selected, **kwargs):
        self.captured_callback = on_model_selected
        return types.SimpleNamespace(success=True)


def _make_event():
    return MessageEvent(
        text="/model",
        message_type=MessageType.TEXT,
        source=SessionSource(platform=Platform.TELEGRAM, chat_id="12345", chat_type="dm"),
    )


@pytest.fixture
def standalone_multiplex_guard(tmp_path, monkeypatch):
    """Standalone gateway home: config.multiplex_profiles False, process guard active."""
    import gateway.run as gateway_run

    home = tmp_path / ".hermes"
    home.mkdir()
    (home / "config.yaml").write_text(
        "model:\n  default: claude-sonnet-4-5\n  provider: anthropic\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("ANTHROPIC_TOKEN", "dummy")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(gateway_run, "_hermes_home", home)
    monkeypatch.setattr("agent.models_dev.fetch_models_dev", dict)
    monkeypatch.setattr(
        "hermes_cli.model_switch_providers.list_picker_providers",
        lambda **_kwargs: [
            {
                "slug": "anthropic",
                "name": "Anthropic",
                "is_current": True,
                "models": ["claude-sonnet-4-5", "claude-opus-4-1"],
                "total_models": 2,
            }
        ],
    )
    monkeypatch.setattr(secret_scope, "_MULTIPLEX_ACTIVE", False)
    monkeypatch.setattr(launch_profile_policy, "_snapshot", None)
    launch_profile_policy.activate_multi_profile_hosting()
    assert secret_scope.is_multiplex_active() is True
    try:
        yield home
    finally:
        secret_scope.set_multiplex_active(False)


@pytest.mark.asyncio
async def test_standalone_picker_callback_scopes_credentials_when_guard_active(
    standalone_multiplex_guard, monkeypatch
):
    import hermes_cli.model_switch as model_switch

    seen = {}
    real_switch = model_switch.switch_model

    def spy_switch(**kwargs):
        seen["scope"] = current_secret_scope()
        try:
            seen["token"] = get_secret("ANTHROPIC_TOKEN")
        except UnscopedSecretError:
            seen["token"] = "<unscoped>"
        return real_switch(**kwargs)

    monkeypatch.setattr(model_switch, "switch_model", spy_switch)

    adapter = _CapturingPickerAdapter()
    runner = object.__new__(GatewayRunner)
    runner.adapters = {Platform.TELEGRAM: adapter}
    runner.config = types.SimpleNamespace(multiplex_profiles=False)
    runner._voice_mode = {}
    runner._session_model_overrides = {}
    runner._running_agents = {}

    # `/model` on the standalone gateway sends the picker (callback captured, not run yet).
    assert await runner._handle_model_command(_make_event()) is None
    callback = adapter.captured_callback
    assert callback is not None

    # The adapter fires the tap later from its callback-query handler: no inbound scope here.
    assert current_secret_scope() is None
    assert secret_scope.is_multiplex_active() is True

    reply = await callback("12345", "claude-opus-4-1", "anthropic")

    # Base: no scope -> get_secret raises -> "Anthropic is not connected".
    assert "not connected" not in reply.lower(), reply
    assert "claude-opus-4-1" in reply, reply
    assert seen["token"] == "dummy"
    assert seen["scope"] is not None and seen["scope"].get("ANTHROPIC_TOKEN") == "dummy"

    session_key = runner._session_key_for_source(_make_event().source)
    override = runner._session_model_overrides[session_key]
    assert override["model"] == "claude-opus-4-1"
    assert override["provider"] == "anthropic"
    assert override["api_key"] == "dummy"
