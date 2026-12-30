"""A cart. The total is: subtotal, then the discount, then tax, then rounding to cents."""
from shop.catalog import price
from shop.discounts import apply_discount
from shop.money import round_money, to_money
from shop.tax import add_tax


class Cart:
    def __init__(self):
        self.lines = []

    def add(self, sku, qty=1):
        self.lines.append((sku, qty))
        return self

    def subtotal(self):
        return sum((price(sku) * qty for sku, qty in self.lines), to_money(0))

    def total(self, region="none", code=None):
        discounted = apply_discount(self.subtotal(), code)
        return round_money(add_tax(discounted, region))
