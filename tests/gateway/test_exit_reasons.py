"""The watchdog exit-reason predicate is shared by its readers in a leaf module (#160013)."""

from __future__ import annotations

import pytest

from gateway import exit_reasons, lifecycle_ledger, memory_status, status


@pytest.mark.parametrize("reason", ["loop_liveness_watchdog", "shutdown_watchdog"])
def test_watchdog_reasons_are_recognised(reason: str) -> None:
    assert exit_reasons.is_watchdog_exit_reason(reason) is True
    assert status.is_watchdog_exit_reason(reason) is True  # status facade re-export stays compatible


@pytest.mark.parametrize("reason", ["graceful_shutdown", ["shutdown_watchdog"], None, 1,
                                    {"shutdown_watchdog": True}])
def test_non_watchdog_reasons_are_rejected(reason) -> None:
    assert exit_reasons.is_watchdog_exit_reason(reason) is False


def test_readers_and_facade_share_the_one_predicate() -> None:
    assert exit_reasons.WATCHDOG_EXIT_REASONS == frozenset({"loop_liveness_watchdog", "shutdown_watchdog"})
    assert (lifecycle_ledger.is_watchdog_exit_reason is exit_reasons.is_watchdog_exit_reason
            and memory_status.is_watchdog_exit_reason is exit_reasons.is_watchdog_exit_reason
            and status.is_watchdog_exit_reason is exit_reasons.is_watchdog_exit_reason)
