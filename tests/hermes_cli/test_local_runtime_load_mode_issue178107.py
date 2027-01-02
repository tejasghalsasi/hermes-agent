"""#178107: managed llama.cpp must let users pick --load-mode and avoid dio for RADV-spilled models."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from hermes_cli.local_runtime import supervisor


@pytest.fixture
def help_engine(tmp_path, monkeypatch):
    executable = tmp_path / "engine" / "llama-server"
    monkeypatch.setattr(supervisor, "runtimes_root", lambda: tmp_path / "runtime")
    monkeypatch.setattr(supervisor, "_engine_help", lambda exe: "-lm, --load-mode MODE\n  dio: use DirectIO if available")

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, "--load-mode MODE", "")

    monkeypatch.setattr(supervisor.subprocess, "run", run)
    return executable


def _spawn_args(tmp_path, monkeypatch, executable, **kwargs):
    commands = []
    monkeypatch.setattr(supervisor, "spawn_server", lambda argv, **kw: (
        commands.append(argv) or SimpleNamespace(pid=123, poll=lambda: 0), None))
    sup = supervisor.LlamaServerSupervisor(executable, tmp_path / "models", port=19001, **kwargs)
    monkeypatch.setattr(sup, "_write_state", lambda: None)
    try:
        sup._spawn()
    finally:
        sup.stop()
    return commands[0]


def test_direct_io_args_selects_explicit_mmap(help_engine):
    assert supervisor._direct_io_args(help_engine, "mmap") == ("--load-mode", "mmap")


def test_supervisor_load_mode_mmap_spawns_mmap(tmp_path, monkeypatch, help_engine):
    argv = _spawn_args(tmp_path, monkeypatch, help_engine, load_mode="mmap")
    index = argv.index("--load-mode")
    assert argv[index:index + 2] == ["--load-mode", "mmap"]


def test_auto_selects_mmap_for_spilled_vulkan_linux(tmp_path, monkeypatch, help_engine):
    monkeypatch.setattr(supervisor.sys, "platform", "linux")
    preset = tmp_path / "presets.ini"
    preset.write_text("[qwen4-35b]\nmodel = /models/qwen4.gguf\noverride-tensor = blk\\.\\d+\\.ffn_.*_exps\\.weight=CPU\n",
                      encoding="utf-8")
    argv = _spawn_args(tmp_path, monkeypatch, help_engine, load_mode="auto", backend="vulkan", preset_path=preset)
    index = argv.index("--load-mode")
    assert argv[index:index + 2] == ["--load-mode", "mmap"]


def test_auto_keeps_dio_for_gpu_resident_vulkan(tmp_path, monkeypatch, help_engine):
    monkeypatch.setattr(supervisor.sys, "platform", "linux")
    preset = tmp_path / "presets.ini"
    preset.write_text("[qwen4-35b]\nmodel = /models/qwen4.gguf\n", encoding="utf-8")
    argv = _spawn_args(tmp_path, monkeypatch, help_engine, load_mode="auto", backend="vulkan", preset_path=preset)
    index = argv.index("--load-mode")
    assert argv[index:index + 2] == ["--load-mode", "dio"]
