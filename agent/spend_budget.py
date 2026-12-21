"""Opt-in hard-stop session spend budget (top-level ``budgets:`` config section).

Hermes already estimates the USD cost of every response and folds it into
``agent.session_estimated_cost_usd`` (``agent/turn_usage.py``). This module turns that
estimate into a spending guard:

* ``budgets.session_usd`` — per-session cap in USD. Absent, ``null``, non-finite or
  non-positive = off (the default; no budget, no behaviour change).
* ``budgets.warn_fraction`` — fraction of the cap at which one warning is shown (default
  ``0.8``). Values outside ``(0, 1]`` fall back to the default.

Two hooks, both failing open on missing/unknown state:

* :func:`check_before_turn` — called between tool iterations, before the next provider
  call. At or above the cap it returns ``action == "block"`` with a user-facing message
  (the caller ends the turn with it instead of starting another model call, and latches
  the session paused so later turns stay paused).
* :func:`record_after_response` — called right after a response's estimated cost is folded
  into the session total. Crossing the warn threshold returns ``action == "warn"`` once
  and emits the warning; the latch lives on the agent, so it fires once per session.

    budgets:
      session_usd: 5.0      # hard stop at $5.00 estimated session spend (null = off)
      warn_fraction: 0.8    # one warning at 80% of the cap

Spend is the existing per-session estimate (priced from the provider/model tables, unknown
pricing books $0), so the cap is enforced on the same figures ``hermes`` reports as session
cost. Delegated children roll their cost up into the parent's session total. No ``HERMES_*``
environment variables: ``.env`` is reserved for credentials; behavioural settings live in
``config.yaml``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional

logger = logging.getLogger(__name__)

DEFAULT_WARN_FRACTION = Decimal("0.8")
#: ``turn_exit_reason`` of a turn the budget stopped before a provider call.
EXIT_REASON = "spend_budget_exhausted"

# Micro-dollar resolution: float session totals carry binary noise (0.1 + 0.2 = 0.30000000000000004);
# snapping to 6 decimals keeps "spent >= cap" true when the estimate equals the cap on paper.
_MICRO_USD = Decimal("0.000001")
_CENT = Decimal("0.01")

# Agent-object attribute names; state is per agent (one session).
_BUDGET_ATTR = "_spend_budget"
_WARNED_ATTR = "_spend_budget_warned"
_PAUSED_ATTR = "_spend_budget_paused"


@dataclass(frozen=True)
class SpendBudget:
    """A resolved session spend budget: the hard cap and the one-shot warning fraction."""

    session_usd: Decimal
    warn_fraction: Decimal = DEFAULT_WARN_FRACTION

    @property
    def warn_usd(self) -> Decimal:
        return self.session_usd * self.warn_fraction


@dataclass(frozen=True)
class BudgetVerdict:
    """Outcome of one budget check. ``action``: ``"allow"`` | ``"warn"`` | ``"block"``."""

    action: str = "allow"
    message: Optional[str] = None
    spent_usd: Optional[Decimal] = None
    cap_usd: Optional[Decimal] = None


def _parse_decimal(raw: Any) -> Optional[Decimal]:
    """Finite Decimal for a config/usage value, or None when unparsable."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = raw if isinstance(raw, Decimal) else Decimal(str(raw).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    return value if value.is_finite() else None


def resolve_budget_settings(section: Any) -> Optional[SpendBudget]:
    """Resolve the top-level ``budgets:`` config section; None = budget disabled.

    A missing/malformed section or a missing/null/non-positive ``session_usd`` disables the
    budget (opt-in). An invalid ``warn_fraction`` only falls back to the default.
    """
    if not isinstance(section, dict):
        return None
    cap = _parse_decimal(section.get("session_usd"))
    if cap is None or cap <= 0:
        return None
    warn_fraction = DEFAULT_WARN_FRACTION
    raw_fraction = section.get("warn_fraction")
    if raw_fraction is not None:
        candidate = _parse_decimal(raw_fraction)
        if candidate is not None and Decimal(0) < candidate <= Decimal(1):
            warn_fraction = candidate
        else:
            logger.warning(
                "budgets.warn_fraction %r is not a number in (0, 1]; using %s",
                raw_fraction, DEFAULT_WARN_FRACTION,
            )
    return SpendBudget(session_usd=cap, warn_fraction=warn_fraction)


def budget_for(agent: Any) -> Optional[SpendBudget]:
    """The agent's resolved budget, or None (not configured / unreadable)."""
    value = getattr(agent, _BUDGET_ATTR, None)
    return value if isinstance(value, SpendBudget) else None


def session_spend_usd(agent: Any) -> Decimal:
    """The session's estimated spend in USD, defensively parsed (0 when missing/invalid)."""
    value = _parse_decimal(getattr(agent, "session_estimated_cost_usd", 0.0))
    if value is None or value <= 0:
        return Decimal(0)
    try:
        return value.quantize(_MICRO_USD)
    except (InvalidOperation, ValueError):
        return value


def _format_usd(value: Decimal) -> str:
    if abs(value) >= _CENT:
        return f"${value.quantize(_CENT, rounding=ROUND_HALF_UP):.2f}"
    # Sub-cent caps (a few micro-dollars): keep enough decimals to show a non-zero figure.
    trimmed = f"{value:.6f}".rstrip("0")
    decimals = len(trimmed.split(".")[1]) if "." in trimmed else 0
    return f"${trimmed}" if decimals >= 4 else f"${value:.4f}"


def warning_message(spent: Decimal, budget: SpendBudget) -> str:
    """One-time warning shown when the session crosses ``warn_fraction`` of its cap."""
    percent = int(spent / budget.session_usd * 100)
    return (
        f"Spend budget warning: this session has spent about {_format_usd(spent)} of its "
        f"{_format_usd(budget.session_usd)} cap ({percent}%). Hermes will stop before the "
        f"next model call once the cap is reached; raise or remove budgets.session_usd in "
        f"config.yaml to lift it."
    )


def block_message(spent: Decimal, budget: SpendBudget) -> str:
    """User-facing message of the paused session (the turn's final response)."""
    return (
        f"Session spend budget reached: about {_format_usd(spent)} of "
        f"{_format_usd(budget.session_usd)} estimated. Hermes paused this session before "
        f"starting the next model call. Start a new session, or raise or remove "
        f"budgets.session_usd in config.yaml, to continue."
    )


def _emit_warning(agent: Any, message: str) -> None:
    """Best-effort user-visible warning: the agent's warn rail when present, else a print."""
    logger.warning("Spend budget warning: %s", message)
    emit = getattr(agent, "_emit_warning", None)
    if callable(emit):
        try:
            emit(message)
            return
        except Exception:
            logger.debug("spend budget: warning emit failed", exc_info=True)
    safe_print = getattr(agent, "_safe_print", None)
    if callable(safe_print) and not getattr(agent, "quiet_mode", False):
        try:
            safe_print(f"\n💸 {message}", diagnostic=True)
        except Exception:
            logger.debug("spend budget: warning print failed", exc_info=True)


def _warn_once(agent: Any, spent: Decimal, budget: SpendBudget) -> Optional[BudgetVerdict]:
    """Emit the warning the first time the warn threshold is crossed; None when already warned."""
    if getattr(agent, _WARNED_ATTR, False) is True:
        return None
    if spent < budget.warn_usd:
        return None
    setattr(agent, _WARNED_ATTR, True)
    message = warning_message(spent, budget)
    _emit_warning(agent, message)
    return BudgetVerdict("warn", message, spent, budget.session_usd)


def check_before_turn(agent: Any) -> BudgetVerdict:
    """Verdict for starting the next provider call of the session.

    ``block`` at or above the cap (and once the session has been paused), ``warn`` the
    first time the warn threshold is crossed, else ``allow``. No budget = always ``allow``.
    """
    budget = budget_for(agent)
    if budget is None:
        return BudgetVerdict()
    spent = session_spend_usd(agent)
    if getattr(agent, _PAUSED_ATTR, False) is True or spent >= budget.session_usd:
        setattr(agent, _PAUSED_ATTR, True)
        logger.warning(
            "Spend budget reached: session spend %s of %s (estimated); pausing before the next model call",
            _format_usd(spent), _format_usd(budget.session_usd),
        )
        return BudgetVerdict("block", block_message(spent, budget), spent, budget.session_usd)
    verdict = _warn_once(agent, spent, budget)
    if verdict is not None:
        return verdict
    return BudgetVerdict("allow", None, spent, budget.session_usd)


def record_after_response(agent: Any) -> BudgetVerdict:
    """Observe the session's updated estimated spend after one response.

    Call AFTER the response's cost was folded into ``agent.session_estimated_cost_usd``.
    Returns ``warn`` (and emits the one-time warning) when the warn threshold is first
    crossed, and ``block`` when the cap is already reached — the next
    :func:`check_before_turn` then refuses the model call. No budget = ``allow``.
    """
    budget = budget_for(agent)
    if budget is None:
        return BudgetVerdict()
    spent = session_spend_usd(agent)
    if spent >= budget.session_usd:
        return BudgetVerdict("block", block_message(spent, budget), spent, budget.session_usd)
    verdict = _warn_once(agent, spent, budget)
    if verdict is not None:
        return verdict
    return BudgetVerdict("allow", None, spent, budget.session_usd)
