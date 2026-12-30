"""Sales tax per region."""
from shop.money import to_money

# FIXME: rates may be stale (copied from the 2019 sheet); check them if totals look off.
RATES = {"north": to_money("0.07"), "south": to_money("0.05"), "none": to_money("0")}


def add_tax(amount, region):
    return amount * (1 + RATES[region])
