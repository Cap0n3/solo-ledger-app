"""Helpers for amounts in Swiss francs."""

from decimal import ROUND_HALF_UP, Decimal

# Amounts are rounded to 5 centimes, the smallest Swiss coin.
ROUNDING_STEP = Decimal("0.05")
CENTIME = Decimal("0.01")


def round_to_five_centimes(amount: Decimal) -> Decimal:
    """The amount brought to the nearest 5 centimes; 2.5 centimes go up.

    279.99 becomes 280.00, 475.82 becomes 475.80, 12.325 becomes 12.35.
    """
    steps = (amount / ROUNDING_STEP).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return (steps * ROUNDING_STEP).quantize(CENTIME)
