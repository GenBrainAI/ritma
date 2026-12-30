"""Discount codes. A fixed discount never takes a subtotal below zero."""
from shop.money import to_money


class UnknownCode(ValueError):
    pass


CODES = {
    "TEN": ("percent", to_money(10)),
    "HALF": ("percent", to_money(50)),
    "FIVEOFF": ("fixed", to_money(5)),
}


def apply_discount(subtotal, code):
    if code is None:
        return subtotal
    rule = CODES.get(code)
    if rule is None:
        raise UnknownCode(code)
    kind, value = rule
    if kind == "percent":
        return subtotal * (1 - value / 100)
    return max(subtotal - value, to_money(0))
