"""#169406: a pinned local/quantized slug should resolve its cached models.dev family entry."""
from __future__ import annotations

import pytest

from agent import models_dev as md

REGISTRY = {
    "lmstudio": {
        "id": "lmstudio",
        "models": {
            "qwen4-35b-a3b": {
                "id": "qwen4-35b-a3b",
                "name": "Qwen4 35B A3B",
                "family": "qwen4",
                "tool_call": True,
                "limit": {"context": 262144, "output": 32768},
            },
        },
    },
    "openrouter": {
        "id": "openrouter",
        "models": {
            "qwen4-35b-a3b": {
                "id": "qwen4-35b-a3b",
                "family": "qwen4",
                "limit": {"context": 262144, "output": 32768},
            },
        },
    },
}


@pytest.fixture(autouse=True)
def _registry(monkeypatch):
    monkeypatch.setattr(md, "fetch_models_dev", lambda *a, **k: REGISTRY)


def test_pinned_slug_family_matches_for_capabilities_and_info():
    for model in ("unsloth/qwen4-35b-a3b@q8_0", "Qwen4-35B-A3B@Q8_0", "unsloth/qwen4-35b-a3b"):
        caps = md.get_model_capabilities("openrouter", model, allow_network=False)
        assert caps is not None, model
        assert caps.context_window == 262144, model
        assert caps.max_output_tokens == 32768, model
        info = md.get_model_info("openrouter", model)
        assert info is not None and info.id == "qwen4-35b-a3b", model
        assert md.lookup_models_dev_context("openrouter", model) == 262144, model


def test_pinned_slug_family_matches_for_custom_local_provider():
    cfg = {"providers": {"lmstudio": {"catalog_provider": "lmstudio"}}}
    for model in ("unsloth/qwen4-35b-a3b@q8_0", "unsloth/qwen4-35b-a3b"):
        caps = md.get_model_capabilities("lmstudio", model, allow_network=False, config=cfg)
        assert caps is not None and caps.context_window == 262144, model


def test_ambiguous_family_does_not_guess(monkeypatch):
    registry = {
        "openrouter": {"models": {
            "qwen4-35b-a3b": {"id": "qwen4-35b-a3b", "family": "qwen4", "limit": {"context": 100}},
            "qwen4-35b-a3b-other": {"id": "qwen4-35b-a3b-other", "family": "qwen4-35b-a3b"},
        }},
    }
    monkeypatch.setattr(md, "fetch_models_dev", lambda *a, **k: registry)
    # Direct key alias still matches exactly; unrelated family match is not guessed.
    assert md.lookup_models_dev_context("openrouter", "unsloth/qwen4-35b-a3b@q8_0") == 100
    assert md.get_model_info("openrouter", "unsloth/unlisted@q8_0") is None
