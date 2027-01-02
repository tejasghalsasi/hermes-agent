"""A restored transcript with several handoff rows seeds the summary from the newest one only."""

from agent.compaction.context_compressor import COMPRESSED_SUMMARY_METADATA_KEY, ContextCompressor


def _compressor() -> ContextCompressor:
    return ContextCompressor(
        model="test/model",
        provider="custom",
        config_context_length=65_536,
        quiet_mode=True,
    )


def _handoff(compressor: ContextCompressor, text: str) -> dict:
    return {
        "role": "assistant",
        "content": compressor._with_summary_prefix(text),
        COMPRESSED_SUMMARY_METADATA_KEY: True,
    }


def test_reopened_transcript_seeds_only_latest_handoff():
    compressor = _compressor()
    transcript = [
        {"role": "system", "content": "Synthetic fixture"},
        _handoff(compressor, "## Constraints & Preferences\nSUPERSEDED-MARKER"),
        _handoff(compressor, "## Constraints & Preferences\nCURRENT-MARKER"),
        {"role": "user", "content": "What is the current rule?"},
    ]
    compressor._scan_window_handoffs(transcript, 1, 3, transcript[1:3])
    assert compressor._previous_summary == "## Constraints & Preferences\nCURRENT-MARKER"


def test_reopened_transcript_skips_empty_latest_handoff():
    compressor = _compressor()
    transcript = [
        {"role": "system", "content": "Synthetic fixture"},
        _handoff(compressor, "## Constraints & Preferences\nEARLIER-MARKER"),
        {"role": "assistant", "content": compressor._with_summary_prefix("")},
        {"role": "user", "content": "What is the current rule?"},
    ]
    compressor._scan_window_handoffs(transcript, 1, 3, transcript[1:3])
    assert compressor._previous_summary == "## Constraints & Preferences\nEARLIER-MARKER"
