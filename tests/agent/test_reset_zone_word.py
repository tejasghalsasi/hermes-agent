"""A zone word written after a full date and time names UTC for both reset readers.

#180855: ``resets at 2026-12-31 14:58:39 UTC`` was read in the host's zone by
``reset_delay_from_message`` (the clock-time alternative accepted a trailing zone word, the
date-and-time alternative did not) and by ``reset_instant_from_message`` for the bare word,
while the parenthesised form ``(UTC)`` worked in that second reader only.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest

from agent.retry_utils import reset_delay_from_message, reset_instant_from_message


@pytest.mark.parametrize("host_zone", ["Europe/Rome", "Asia/Tokyo"])
def test_reset_delay_reads_a_zone_word_after_the_timestamp_as_utc(monkeypatch, host_zone):
    monkeypatch.setenv("TZ", host_zone)
    time.tzset()
    try:
        reset = datetime.now(UTC) + timedelta(hours=2)
        stamp = f"{reset:%Y-%m-%d %H:%M:%S}"
        for tail in (stamp.replace(" ", "T") + "Z", stamp + " UTC", stamp + " (UTC)", stamp + " GMT"):
            text = f"Rate limit exceeded. Your quota resets at {tail}"
            assert reset_delay_from_message(text) == pytest.approx(7200, abs=30), (host_zone, tail)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_reset_instant_agrees_on_a_bare_and_a_parenthesised_zone_word(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Rome")
    time.tzset()
    try:
        now = datetime(2026, 11, 19, 9, 0, tzinfo=UTC).timestamp()
        expected = datetime(2026, 11, 19, 12, 0, tzinfo=UTC).timestamp()
        for tail in ("2026-11-19 12:00:00 UTC", "2026-11-19 12:00:00 (UTC)", "2026-11-19T12:00:00Z",
                     "2026-11-19 12:00 UTC", "2026-11-19 12:00 (UTC)"):
            text = f"rate limit: quota resets at {tail}"
            assert reset_instant_from_message(text, now=now) == expected, tail
    finally:
        monkeypatch.undo()
        time.tzset()


def test_zai_sentence_with_a_stated_zone_word_is_not_shifted_to_china_time(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        now = datetime(2026, 11, 19, 9, 0, tzinfo=UTC).timestamp()
        text = "Usage limit reached for 5 hour. Your limit will reset at 2026-11-19 12:00:00 UTC"
        assert reset_instant_from_message(text, now=now) == datetime(2026, 11, 19, 12, 0, tzinfo=UTC).timestamp()
    finally:
        monkeypatch.undo()
        time.tzset()
