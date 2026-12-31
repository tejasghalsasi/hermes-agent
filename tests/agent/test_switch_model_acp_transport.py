"""Regression tests for #181154: switch_model() must refresh the ACP launch spec.

``agent.acp_command`` / ``agent.acp_args`` are resolved at construction from the
launch runtime and are what ``agent/subagents/config.py`` copies into a
delegate_task child.  ``switch_model`` changed the provider, model and client but
never touched them, so a chat switched from one external_process provider to
another kept the previous provider's command: the parent answered on the new
provider while every child launched the old binary and exited at once.
"""

from unittest.mock import MagicMock, patch

from agent.agent_runtime_helpers import switch_model


def _make_agent(current_provider, acp_command=None, acp_args=None):
    """Bare agent with the minimum attributes switch_model touches (see
    tests/agent/test_switch_model_pool_reload.py for the same fixture shape)."""
    agent = MagicMock(name=f"Agent[{current_provider}]")
    agent.provider = current_provider
    agent.model = "current-model"
    agent.base_url = f"https://{current_provider}.example/v1"
    agent.api_key = f"{current_provider}-key"
    agent.api_mode = "chat_completions"
    agent.client = MagicMock(name="Client")
    agent._client_kwargs = {"api_key": "***", "base_url": f"https://{current_provider}.example/v1"}
    agent._anthropic_client = None
    agent._anthropic_api_key = ""
    agent._anthropic_base_url = None
    agent._is_anthropic_oauth = False
    agent._config_context_length = None
    agent._transport_cache = {}
    agent._cached_system_prompt = "cached-system-prompt"
    agent.context_compressor = None
    agent._use_prompt_caching = False
    agent._use_native_cache_layout = False
    agent._primary_runtime = {}
    agent._fallback_activated = False
    agent._fallback_index = 0
    agent._fallback_chain = []
    agent._fallback_model = None
    agent._credential_pool = None
    agent.acp_command = acp_command
    agent.acp_args = list(acp_args or [])
    agent._anthropic_prompt_cache_policy = MagicMock(return_value=(False, False))
    agent._ensure_lmstudio_runtime_loaded = MagicMock()
    return agent


def _switch(agent, provider, base_url):
    with patch(
        "hermes_cli.runtime_provider_backends._is_external_process_provider",
        lambda name: name in {"claude-acp", "copilot-acp"},
    ), patch(
        "hermes_cli.auth.resolve_external_process_provider_credentials",
        return_value={"command": "claude", "args": ["--acp", "--stdio"]},
    ):
        switch_model(
            agent,
            new_model="claude-sonnet-4.5",
            new_provider=provider,
            api_key="new-key",
            base_url=base_url,
            api_mode="chat_completions",
        )


def test_switch_between_external_process_providers_refreshes_the_launch_command():
    agent = _make_agent("copilot-acp", acp_command="python.exe", acp_args=["-m", "copilot_acp"])

    _switch(agent, "claude-acp", "acp://claude")

    assert agent.acp_command == "claude", "children would still launch the previous provider's binary"
    assert agent.acp_args == ["--acp", "--stdio"]


def test_switch_to_http_provider_clears_the_launch_command():
    agent = _make_agent("copilot-acp", acp_command="python.exe", acp_args=["-m", "copilot_acp"])

    _switch(agent, "anthropic", "https://api.anthropic.com")

    assert agent.acp_command is None
    assert agent.acp_args == []


def test_same_provider_switch_keeps_the_launch_command():
    agent = _make_agent("claude-acp", acp_command="claude", acp_args=["--acp"])

    _switch(agent, "claude-acp", "acp://claude")

    assert agent.acp_command == "claude"
    assert agent.acp_args == ["--acp"]
