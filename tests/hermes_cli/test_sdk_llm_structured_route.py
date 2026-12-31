"""SDK structured()/astructured() carry the gated provider and model overrides to the host."""

import asyncio
from types import SimpleNamespace

import pytest

from agent.plugin_llm import (
    PluginLlmStructuredResult,
    PluginLlmTrustError,
    PluginLlmUsage,
    _TrustPolicy,
    make_plugin_llm_for_test,
)
from hermes_cli.plugin_sdk.llm import _Llm
from hermes_sdk import Completion
from hermes_sdk.testing import FakeLlm


def _result() -> PluginLlmStructuredResult:
    return PluginLlmStructuredResult(
        text='{"verdict": "ok"}', provider="openrouter", model="vendor/model-id", agent_id="default",
        usage=PluginLlmUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        parsed={"verdict": "ok"}, content_type="json", audit={},
    )


class _Host:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def complete_structured(self, **call: object) -> PluginLlmStructuredResult:
        self.calls.append(call)
        return _result()

    async def acomplete_structured(self, **call: object) -> PluginLlmStructuredResult:
        self.calls.append(call)
        return _result()


def _facade(host: object) -> _Llm:
    ctx = SimpleNamespace(llm=host, models=SimpleNamespace(usage_cost=lambda *_: None))
    return _Llm(ctx, lambda: None)


def test_sdk_structured_forwards_provider_and_model_to_the_host() -> None:
    host = _Host()
    llm = _facade(host)
    done = llm.structured("Judge", ["draft"], provider="openrouter", model="vendor/model-id")
    assert isinstance(done, Completion) and (done.provider, done.model) == ("openrouter", "vendor/model-id")
    assert (host.calls[0]["provider"], host.calls[0]["model"]) == ("openrouter", "vendor/model-id")
    asyncio.run(llm.astructured("Judge", ["draft"], provider="anthropic", model="claude-x"))
    assert (host.calls[1]["provider"], host.calls[1]["model"]) == ("anthropic", "claude-x")


def test_sdk_structured_without_overrides_sends_none() -> None:
    host = _Host()
    _facade(host).structured("Judge", ["draft"])
    assert host.calls[0]["provider"] is None and host.calls[0]["model"] is None


def test_structured_overrides_are_gated_by_the_plugin_llm_trust_flags() -> None:
    def caller(**call: object) -> tuple[str, str, object]:
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"verdict": "ok"}'))])
        return ("openrouter", "vendor/model-id", response)

    strict = make_plugin_llm_for_test(plugin_id="route-probe", policy=_TrustPolicy(plugin_id="route-probe"), sync_caller=caller)
    with pytest.raises(PluginLlmTrustError, match="allow_provider_override"):
        _facade(strict).structured("Judge", ["draft"], provider="openrouter")
    with pytest.raises(PluginLlmTrustError, match="allow_model_override"):
        _facade(strict).structured("Judge", ["draft"], model="vendor/model-id")

    allowed = make_plugin_llm_for_test(
        plugin_id="route-probe",
        policy=_TrustPolicy(
            plugin_id="route-probe", allow_provider_override=True, allowed_providers=frozenset({"openrouter"}),
            allow_model_override=True, allowed_models=frozenset({"vendor/model-id"}),
        ),
        sync_caller=caller,
    )
    done = _facade(allowed).structured("Judge", ["draft"], provider="openrouter", model="vendor/model-id")
    assert (done.provider, done.model) == ("openrouter", "vendor/model-id")
    with pytest.raises(PluginLlmTrustError, match="not in"):
        _facade(allowed).structured("Judge", ["draft"], provider="other")


def test_fake_llm_records_structured_provider_and_model() -> None:
    llm = FakeLlm(structured=lambda **call: Completion(text="{}", model=str(call.get("model") or "stub")))
    llm.structured("Judge", ["draft"], provider="openrouter", model="vendor/model-id", task="seat")
    assert llm.calls == [{"instructions": "Judge", "inputs": ["draft"], "task": "seat",
                          "provider": "openrouter", "model": "vendor/model-id"}]
    llm.calls.clear()
    asyncio.run(llm.astructured("Judge", ["draft"]))
    assert llm.calls == [{"instructions": "Judge", "inputs": ["draft"]}]
