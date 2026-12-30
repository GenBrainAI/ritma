from shop.money import to_money

PRICES = {
    "pen": to_money("1.35"),
    "book": to_money("12.50"),
    "lamp": to_money("26.75"),
    "mug": to_money("4.45"),
}


def price(sku):
    try:
        return PRICES[sku]
    except KeyError:
        raise KeyError(f"unknown sku {sku}") from None
