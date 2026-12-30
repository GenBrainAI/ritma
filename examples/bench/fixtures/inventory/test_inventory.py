import pytest

from inventory import Inventory


def test_remove_some():
    inv = Inventory()
    inv.add("apple", 3)
    inv.remove("apple", 2)
    assert inv.stock == {"apple": 1}


def test_remove_more_than_stock_raises_and_keeps_stock():
    inv = Inventory()
    inv.add("apple", 1)
    with pytest.raises(ValueError):
        inv.remove("apple", 2)
    assert inv.stock == {"apple": 1}


def test_remove_unknown_item_raises():
    with pytest.raises(ValueError):
        Inventory().remove("pear", 1)
