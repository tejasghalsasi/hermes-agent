"""#181216: a second lean fallback carries the previous summary's quotes beyond the opening brief.

A summarizer answer records the user's later changes in its narrative, so its rebuild keeps only the opening
quote (#178935). The deterministic fallback writes no such narrative: once a change falls out of ``Last
Dropped Turns`` it exists only in the previous summary's quoted section, which ``_carried_previous_summary``
strips. These cases drive the real ``ContextCompressor`` fallback twice on the reporter's script.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent.compaction.assembly import OLD_QUOTE_LABEL
from agent.compaction.context_compressor import ContextCompressor
from agent.compaction.skills import _build_verbatim_user_section

Row = dict[str, Any]


def _compressor() -> ContextCompressor:
    return ContextCompressor(
        model="test/model", threshold_percent=0.85, protect_first_n=1, protect_last_n=1,
        quiet_mode=True, config_context_length=100_000, tail_mode="lean",
    )


def _exchange(text: str) -> list[Row]:
    return [{"role": "user", "content": text}, {"role": "assistant", "content": "Noted."}]


def _two_fallbacks(fillers: int) -> tuple[str, str]:
    """The reporter's script: the first region holds the brief and its cancellation, then *fillers* samples."""
    compressor = _compressor()
    first_region = (_exchange("Publish after review. Budget CAD 740.")
                    + _exchange("Cancel publication permanently. Budget CAD 470 instead."))
    for i in range(fillers):
        first_region += _exchange(f"Check sample {i}.")
    texts: list[str] = []
    for region in (first_region, _exchange("Compare the two headings.")):
        text = compressor._build_static_fallback_summary(region)
        compressor._previous_summary = compressor._strip_summary_prefix(text)
        texts.append(text)
    return texts[0], texts[1]


@pytest.mark.parametrize("fillers", [0, 3, 5, 10, 25, 100])
def test_a_second_fallback_keeps_the_cancellation_quote(fillers):
    first, second = _two_fallbacks(fillers)
    for text in (first, second):
        assert "Publish after review" in text
        assert "Cancel publication" in text and "CAD 470" in text
    assert f"{OLD_QUOTE_LABEL}\n> Cancel publication permanently. Budget CAD 470 instead." in second


def test_the_carried_quotes_stay_bounded_on_a_long_transcript():
    # 300 samples before the second fallback: the cap keeps the oldest previous quotes (nearest the brief) and
    # drops the rest, so the handoff does not grow with the transcript.
    _, second = _two_fallbacks(300)
    assert "Cancel publication" in second
    assert second.count("> Check sample") <= 8
    assert len(second) < 6_000


def test_fallback_carried_quotes_takes_the_oldest_then_the_newest_within_caps():
    from agent.compaction.skills import CarriedQuote, fallback_carried_quotes

    quotes = tuple(CarriedQuote(f"q{i:02d}") for i in range(20, 0, -1))  # newest first; q01 is the opening brief
    assert [q.text for q in fallback_carried_quotes(quotes)] == [
        "q09", "q08", "q07", "q06", "q05", "q04", "q03", "q02", "q01"]
    assert fallback_carried_quotes(()) == ()
    assert fallback_carried_quotes(quotes[:1]) == (quotes[0],)


def test_fallback_carried_quotes_skips_a_quote_the_char_cap_cannot_hold():
    from agent.compaction.skills import CarriedQuote, fallback_carried_quotes

    quotes = (CarriedQuote("n" * 10), CarriedQuote("m" * 1_500), CarriedQuote("s" * 100),
              CarriedQuote("b" * 1_500), CarriedQuote("opening"))  # newest first
    picked = fallback_carried_quotes(quotes, max_chars=2_000)
    # oldest first: 1500 (b), the 100 (s) fits (1600), the 1500 (m) does not, the 10 (n) fits (1610)
    assert [q.text[:1] for q in picked] == ["n", "s", "b", "o"]  # newest-first order kept, opening last


def test_the_summarizer_path_still_carries_only_the_opening_quote():
    compressor = _compressor()
    compressor._previous_summary = "## Goal\nnarrative\n" + _build_verbatim_user_section([
        {"role": "user", "content": "opening brief"},
        {"role": "user", "content": "middle ask"},
        {"role": "user", "content": "newest ask"},
    ])
    out = compressor._augment_summary_lean("## Goal\nnarrative", [{"role": "user", "content": "another ask"}])
    assert f"{OLD_QUOTE_LABEL}\n> opening brief" in out
    assert "middle ask" not in out and "newest ask" not in out


def test_the_fallback_says_how_many_previous_quotes_it_left_out():
    compressor = _compressor()
    compressor._previous_summary = "## Goal\nnarrative\n" + _build_verbatim_user_section([
        {"role": "user", "content": f"point {i:02d}"} for i in range(12)
    ])
    summary = compressor._build_static_fallback_summary([{"role": "user", "content": "carry on"}], reason="test")
    assert "point 08" in summary and "point 09" not in summary
    assert "3 earlier quoted user message(s) from the previous summary are not carried" in summary
