"""Non-Windows unified-memory hosts size llama-server's prompt cache from UMA headroom."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from hermes_cli.local_runtime import hardware as hw
from hermes_cli.local_runtime import presets
from hermes_cli.local_runtime.estimator import HardwareBudget, ModelProfile

G = 1 << 30


def test_uma_headroom_budget_is_80_percent_of_ram():
    budget = hw._uma_budget(24 * G, 24 * G)
    assert budget.usable_vram_bytes == int(24 * G * 0.80)
    assert budget.uma is True


def test_prompt_cache_uses_uma_headroom_and_plain_footprint_off_windows():
    budget = HardwareBudget(int(19.2 * G), 24 * G, 0, uma=True, platform="darwin")
    footprint = int(13.02 * G)

    cache = hw.prompt_cache_bytes(budget, footprint)

    assert cache == int(19.2 * G) - footprint  # 6.18 GiB leftover, below the 8 GiB cap
    assert cache < hw._PROMPT_CACHE_MAX
    assert hw.prompt_cache_bytes(budget, 10 * G) == hw._PROMPT_CACHE_MAX
    assert hw.prompt_cache_bytes(budget, int(19.0 * G)) == 0  # below 512 MiB: off


def test_prompt_cache_non_windows_uma_residents_share_headroom():
    budget = HardwareBudget(int(19.2 * G), 24 * G, 0, uma=True, platform="linux")
    each = hw.prompt_cache_bytes(budget, 8 * G, residents=2)
    assert each == (int(19.2 * G) - 2 * 8 * G) // 2
    assert 2 * (each + 8 * G) <= budget.usable_vram_bytes


def test_prompt_cache_windows_and_non_uma_behaviour_is_unchanged():
    live_windows = HardwareBudget(0, 0, 0, uma=True, commit_room_bytes=int(45.7 * G), platform="win32")
    assert hw.prompt_cache_bytes(live_windows, 20 * G) == hw._PROMPT_CACHE_MAX

    # Windows without a commit-room reading, and non-UMA hosts, keep the engine default.
    assert hw.prompt_cache_bytes(
        HardwareBudget(int(19.2 * G), 24 * G, 0, uma=True, platform="win32"), 13 * G
    ) is None
    assert hw.prompt_cache_bytes(
        HardwareBudget(int(19.2 * G), 24 * G, 0, uma=False, platform="darwin"), 13 * G
    ) is None
    assert hw.prompt_cache_bytes(None, 13 * G) is None


def _staged(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    gguf = tmp_path / "model.gguf"
    gguf.touch()
    monkeypatch.setattr(presets, "read_gguf_header", lambda p: SimpleNamespace(path=p, sampling_defaults={}))
    monkeypatch.setattr(
        presets,
        "profile_from_gguf",
        lambda h: ModelProfile(name="model", weights_bytes=8 * G, embd_table_bytes=0, n_ctx_train=65536, layers=[]),
    )
    return gguf


def test_preset_writes_cache_ram_for_uma_capacity_on_macos_and_linux(tmp_path, monkeypatch):
    gguf = _staged(tmp_path, monkeypatch)
    darwin = HardwareBudget(int(19.2 * G), 24 * G, 0, uma=True, platform="darwin")
    linux = replace(darwin, platform="linux")
    windows = replace(darwin, platform="win32")

    for budget in (darwin, linux):
        entry = presets.preset_for_model(gguf, budget, set())
        assert entry.refusal is None
        assert "cache-ram" in entry.keys
        assert 0 < int(entry.keys["cache-ram"]) <= 8192

    assert "cache-ram" not in presets.preset_for_model(gguf, windows, set()).keys
    assert "cache-ram" not in presets.preset_for_model(gguf, replace(darwin, uma=False), set()).keys
