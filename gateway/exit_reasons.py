"""Exit reasons stamped by the out-of-loop watchdogs before they hard-exit a wedged gateway.

Kept in a leaf module so the lifecycle ledger and the memory rollup can classify a carried
watchdog exit without importing the ``gateway.status`` facade (#160013).
"""

from __future__ import annotations

from typing import Any

# ``exit_reason`` values the out-of-loop watchdogs (gateway/shutdown_watchdog.py) stamp together with
# ``gateway_state: degraded`` right before they hard-exit a wedged process (#113372).
WATCHDOG_EXIT_REASONS = frozenset({"loop_liveness_watchdog", "shutdown_watchdog"})


def is_watchdog_exit_reason(reason: Any) -> bool:  # str check first: an unhashable one would raise
    return isinstance(reason, str) and reason in WATCHDOG_EXIT_REASONS
