from shop.cart import Cart


def receipt(cart: Cart, region="none", code=None) -> str:
    lines = [f"{sku} x{qty}" for sku, qty in cart.lines]
    return "\n".join(lines + [f"total {cart.total(region, code)}"])
