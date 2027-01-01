"""WebKit read-aloud must get an MP3 from /api/audio/speak, not Ogg, while voice-bubble
platforms keep their Opus conversion (#181559)."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from gateway.session_context import scoped_session_platform
from hermes_cli import web_server
from tools import tts_tool

MODEL_TEXT = "Hello from read aloud"


def _copy_command() -> str:
    """Cross-platform command provider that copies {input_path} -> {output_path}."""
    return (
        f'"{sys.executable}" -c "import shutil, sys; '
        f'shutil.copyfile(sys.argv[1], sys.argv[2])" {{input_path}} {{output_path}}'
    )


def _command_config() -> dict:
    return {
        "provider": "kokoro",
        "providers": {
            "kokoro": {
                "type": "command",
                "command": _copy_command(),
                "output_format": "mp3",
                "voice_compatible": True,
            }
        },
    }


def _fake_convert(path: str) -> str:
    target = Path(path).with_suffix(".ogg")
    target.write_bytes(b"OggS" + b"\x00" * 40)
    return str(target)


@pytest.fixture
def client(_isolate_hermes_home):
    c = TestClient(web_server.app)
    c.headers[web_server._SESSION_HEADER_NAME] = web_server._SESSION_TOKEN
    return c


def test_speak_webapp_command_provider_stays_mp3(client, monkeypatch):
    """voice_compatible:true must not force Opus onto the browser's /api/audio/speak."""
    monkeypatch.setattr(tts_tool, "_load_tts_config", lambda: _command_config())
    convert = Mock(side_effect=_fake_convert)
    monkeypatch.setattr(tts_tool, "_convert_to_opus", convert)
    monkeypatch.setattr(tts_tool, "_ensure_opus_codec", lambda _path: "opus")

    response = client.post("/api/audio/speak", json={"text": MODEL_TEXT})

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["mime_type"] == "audio/mpeg"
    assert payload["data_url"].startswith("data:audio/mpeg;base64,")
    # No ffmpeg/opus conversion was needed for a platform that does not ask for Opus.
    convert.assert_not_called()


def test_telegram_still_converts_voice_compatible_command_provider(monkeypatch):
    monkeypatch.setattr(tts_tool, "_load_tts_config", lambda: _command_config())
    calls = []
    def convert_and_record(path: str) -> str:
        calls.append(path)
        return _fake_convert(path)
    monkeypatch.setattr(tts_tool, "_convert_to_opus", convert_and_record)
    monkeypatch.setattr(tts_tool, "_ensure_opus_codec", lambda _path: "opus")

    with scoped_session_platform("telegram"):
        result = json.loads(tts_tool.text_to_speech_tool(MODEL_TEXT))

    assert result["success"] is True
    assert result["file_path"].endswith(".ogg")
    assert result["voice_compatible"] is True
    assert result["media_tag"].startswith("[[audio_as_voice]]")
    assert len(calls) == 1


def test_discord_voice_marker_stays_set_with_command_provider(monkeypatch):
    monkeypatch.setattr(tts_tool, "_load_tts_config", lambda: _command_config())
    monkeypatch.setattr(tts_tool, "_convert_to_opus", _fake_convert)
    monkeypatch.setattr(tts_tool, "_ensure_opus_codec", lambda _path: "opus")

    with scoped_session_platform("discord"):
        result = json.loads(tts_tool.text_to_speech_tool(MODEL_TEXT))

    # Discord's adapter transcodes at send time; the voice marker/flag must still be set.
    assert result["success"] is True
    assert result["voice_compatible"] is True
    assert result["media_tag"].startswith("[[audio_as_voice]]")
