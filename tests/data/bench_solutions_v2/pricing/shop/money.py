"""Money helpers. Amounts are Decimals; totals are rounded to cents, half up."""
from decimal import ROUND_HALF_UP, Decimal


def to_money(value) -> Decimal:
    return Decimal(str(value))


def round_money(amount: Decimal) -> Decimal:
    return Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
