"""Simple stake payout calculator: odds * stake = total.

Pure stdlib helpers shared by the Telegram bot and tests:
  - parse_calc_input("2.5 * 1000") -> (2.5, 1000.0)
  - calc_payout(2.5, 1000) -> PayoutResult(total=2500, profit=1500)
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass


class CalculatorError(ValueError):
    """Validation/parsing error with a stable machine-readable code."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PayoutResult:
    odds: float
    stake: float
    total: float
    profit: float


_NUMBER_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")
_MULTIPLIERS = ("×", "✕", "✖", "х", "x", "X")


def parse_calc_input(text: str) -> tuple[float, float]:
    """Parse ``odds stake`` or ``odds * stake`` into two floats.

    Accepts optional leading ``/calc``, comma decimals (``2,5``),
    multiplication signs (``*``, ``×``, ``x``) and trailing ``₽``/``руб``.
    Raises CalculatorError("format") when the expression is not two numbers.
    """
    raw = (text or "").strip()
    if raw.startswith("/"):
        parts = raw.split(maxsplit=1)
        raw = parts[1].strip() if len(parts) > 1 else ""
    for symbol in _MULTIPLIERS:
        raw = raw.replace(symbol, " * ")
    for suffix in ("₽", "руб.", "руб", "rub"):
        raw = raw.replace(suffix, " ")
    raw = raw.replace("=", " ")

    tokens = [t for t in re.split(r"\s*\*\s*|\s+", raw.strip()) if t]
    if len(tokens) != 2:
        raise CalculatorError("format")

    values = []
    for token in tokens:
        if not _NUMBER_RE.match(token):
            raise CalculatorError("format")
        try:
            values.append(float(token.replace(",", ".")))
        except ValueError as exc:
            raise CalculatorError("format") from exc
    return values[0], values[1]


def calc_payout(odds: float, stake: float) -> PayoutResult:
    """Calculate ``total = odds * stake`` and net profit after validation."""
    try:
        odds = float(odds)
        stake = float(stake)
    except (TypeError, ValueError) as exc:
        raise CalculatorError("format") from exc

    if not math.isfinite(odds) or odds <= 1:
        raise CalculatorError("odds")
    if not math.isfinite(stake) or stake <= 0:
        raise CalculatorError("stake")

    total = odds * stake
    if not math.isfinite(total):
        raise CalculatorError("format")
    profit = total - stake
    return PayoutResult(odds=odds, stake=stake, total=total, profit=profit)
