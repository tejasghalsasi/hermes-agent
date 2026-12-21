"""Regression tests for #173860: WAV-native TTS providers must emit Ogg/Opus voice bubbles.

``_finalize_wav_output`` used to run plain ffmpeg with no codec args, so an ``.ogg`` target got
whatever ffmpeg's build default Ogg encoder happened to be (Vorbis on 6.x, FLAC-in-Ogg on newer)
instead of Opus. Telegram/WhatsApp voice bubbles reject both.
"""

import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest

from speech.synthesis import delivery


def _write_real_wav(path: Path, seconds: float = 0.2, rate: int = 22050) -> None:
    frames = b"".join(
        struct.pack("<h", int(12000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(int(rate * seconds)))
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(frames)


def _fake_wav_bytes() -> bytes:
    return b"RIFF" + struct.pack("<I", 36) + b"WAVE" + b"\x00" * 64


def _ffmpeg_has_libopus(ffmpeg: str) -> bool:
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and b"libopus" in (result.stdout or b"")


def _require_real_ffmpeg():
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("ffmpeg/ffprobe not installed")
    assert ffmpeg and ffprobe
    if not _ffmpeg_has_libopus(ffmpeg):
        pytest.skip("ffmpeg on PATH lacks the libopus encoder")
    return ffmpeg, ffprobe


@pytest.fixture
def stub_ffmpeg(monkeypatch):
    """Capture ``_ffmpeg_run`` invocations and emulate a successful encode."""
    calls: list[list[str]] = []

    def fake_run(ffmpeg, args, **kwargs):
        calls.append(args)
        Path(args[-1]).write_bytes(b"OggS-stub")
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(delivery, "_ffmpeg_run", fake_run)
    monkeypatch.setattr(
        delivery.shutil, "which", lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None)
    return calls


def _assert_opus_codec_args(args: list[str]) -> None:
    assert "-acodec" in args and "libopus" in args, args
    start = args.index("-acodec")
    assert args[start:start + len(delivery._OPUS_VOICE_ARGS)] == delivery._OPUS_VOICE_ARGS


class TestFinalizeWavOutputCodec:
    @pytest.mark.parametrize("suffix", [".ogg", ".oga"])
    def test_ogg_family_target_forces_opus_encoder(self, tmp_path, stub_ffmpeg, suffix):
        wav = tmp_path / "reply.wav"
        wav.write_bytes(_fake_wav_bytes())
        out = tmp_path / f"reply{suffix}"

        result = delivery._finalize_wav_output(str(wav), str(out))

        assert result == str(out)
        assert len(stub_ffmpeg) == 1
        args = stub_ffmpeg[0]
        assert args[:2] == ["-i", str(wav)]
        _assert_opus_codec_args(args)
        assert args[-1] == str(out)
        assert not wav.exists()
        assert out.exists()

    def test_mp3_target_keeps_ffmpeg_default_encoder(self, tmp_path, stub_ffmpeg):
        wav = tmp_path / "reply.wav"
        wav.write_bytes(_fake_wav_bytes())
        out = tmp_path / "reply.mp3"

        result = delivery._finalize_wav_output(str(wav), str(out))

        assert result == str(out)
        args = stub_ffmpeg[0]
        assert "libopus" not in args
        assert "-acodec" not in args

    def test_same_wav_path_is_a_noop(self, tmp_path, stub_ffmpeg):
        wav = tmp_path / "reply.wav"
        payload = _fake_wav_bytes()
        wav.write_bytes(payload)

        assert delivery._finalize_wav_output(str(wav), str(wav)) == str(wav)

        assert stub_ffmpeg == []
        assert wav.read_bytes() == payload

    def test_missing_ffmpeg_renames_wav(self, tmp_path, monkeypatch):
        monkeypatch.setattr(delivery.shutil, "which", lambda name: None)
        wav = tmp_path / "reply.wav"
        payload = _fake_wav_bytes()
        wav.write_bytes(payload)
        out = tmp_path / "reply.ogg"

        assert delivery._finalize_wav_output(str(wav), str(out)) == str(out)
        assert out.read_bytes() == payload
        assert not wav.exists()

    def test_libopus_unavailable_falls_back_to_wav_instead_of_non_opus_ogg(
            self, tmp_path, monkeypatch):
        """A build without libopus must not silently write Vorbis/FLAC-in-Ogg."""
        calls: list[list[str]] = []

        def fake_run(ffmpeg, args, **kwargs):
            calls.append(args)
            stderr = b"Unknown encoder 'libopus'"
            if kwargs.get("check"):
                raise subprocess.CalledProcessError(1, ffmpeg, stderr=stderr)
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=stderr)

        monkeypatch.setattr(delivery, "_ffmpeg_run", fake_run)
        monkeypatch.setattr(delivery.shutil, "which", lambda name: "/usr/bin/ffmpeg")
        wav = tmp_path / "reply.wav"
        payload = _fake_wav_bytes()
        wav.write_bytes(payload)
        out = tmp_path / "reply.ogg"

        result = delivery._finalize_wav_output(str(wav), str(out))

        assert result == str(out)
        assert len(calls) == 1
        _assert_opus_codec_args(calls[0])
        # The WAV is preserved under the requested name so the central container repair can
        # either transcode it or rename it to an honest .wav — never a broken non-Opus .ogg.
        assert out.read_bytes() == payload
        assert not wav.exists()

    def test_non_opus_conversion_failure_raises(self, tmp_path, monkeypatch):
        def fake_run(ffmpeg, args, **kwargs):
            stderr = b"Invalid data found when processing input"
            if kwargs.get("check"):
                raise subprocess.CalledProcessError(1, ffmpeg, stderr=stderr)
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=stderr)

        monkeypatch.setattr(delivery, "_ffmpeg_run", fake_run)
        monkeypatch.setattr(delivery.shutil, "which", lambda name: "/usr/bin/ffmpeg")
        wav = tmp_path / "reply.wav"
        wav.write_bytes(_fake_wav_bytes())
        out = tmp_path / "reply.mp3"

        with pytest.raises(RuntimeError, match="ffmpeg conversion failed"):
            delivery._finalize_wav_output(str(wav), str(out))
        assert wav.exists()


class TestWriteWavBytesAsCodec:
    @pytest.mark.parametrize("suffix", [".ogg", ".oga"])
    def test_ogg_family_target_forces_opus_encoder(self, tmp_path, stub_ffmpeg, suffix):
        out = tmp_path / f"gemini{suffix}"

        result = delivery._write_wav_bytes_as(_fake_wav_bytes(), str(out))

        assert result == str(out)
        assert len(stub_ffmpeg) == 1
        _assert_opus_codec_args(stub_ffmpeg[0])

    def test_mp3_target_keeps_ffmpeg_default_encoder(self, tmp_path, stub_ffmpeg):
        out = tmp_path / "gemini.mp3"

        assert delivery._write_wav_bytes_as(_fake_wav_bytes(), str(out)) == str(out)
        assert "libopus" not in stub_ffmpeg[0]


class TestFinalizeWavOutputRealFfmpeg:
    @pytest.mark.parametrize("suffix", [".ogg", ".oga"])
    def test_produced_codec_is_opus(self, tmp_path, suffix):
        _ffmpeg, ffprobe = _require_real_ffmpeg()
        wav = tmp_path / "reply.wav"
        _write_real_wav(wav)
        out = tmp_path / f"reply{suffix}"

        result = delivery._finalize_wav_output(str(wav), str(out))

        assert result == str(out)
        assert out.read_bytes()[:4] == b"OggS"
        probe = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(out)],
            capture_output=True, text=True, timeout=15, check=False)
        assert probe.returncode == 0, probe.stderr
        assert probe.stdout.strip() == "opus"
