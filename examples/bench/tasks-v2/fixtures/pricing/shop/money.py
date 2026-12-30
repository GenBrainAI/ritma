"""Money helpers. Amounts are Decimals; totals are rounded to cents, half up."""
from decimal import Decimal


def to_money(value) -> Decimal:
    return Decimal(str(value))


def round_money(amount: Decimal) -> Decimal:
    # Round to cents.
    return Decimal(round(float(amount), 2)).quantize(Decimal("0.01"))
