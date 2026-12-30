from decimal import Decimal

from shop.cart import Cart


def test_plain_total():
    assert Cart().add("book", 2).total() == Decimal("25.00")


def test_tax_only():
    assert Cart().add("lamp").total("north") == Decimal("28.62")


def test_rounds_half_up():
    # 1.35 * 1.05 = 1.4175 -> 1.42; 4.45 * 1.05 = 4.6725 -> 4.67; 2.675 must round to 2.68.
    assert Cart().add("pen").total("south") == Decimal("1.42")
    from shop.money import round_money
    assert round_money(Decimal("2.675")) == Decimal("2.68")
    assert round_money(Decimal("0.125")) == Decimal("0.13")


def test_discount_applies_before_tax():
    # (26.75 - 5) * 1.07 = 23.2725 -> 23.27
    assert Cart().add("lamp").total("north", "FIVEOFF") == Decimal("23.27")


def test_percent_discount_before_tax():
    # 12.50 * 0.9 * 1.07 = 12.0375 -> 12.04
    assert Cart().add("book").total("north", "TEN") == Decimal("12.04")


def test_fixed_discount_never_goes_negative():
    assert Cart().add("pen").total("north", "FIVEOFF") == Decimal("0.00")
