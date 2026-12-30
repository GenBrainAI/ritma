class Inventory:
    def __init__(self):
        self.stock = {}

    def add(self, item, count):
        self.stock[item] = self.stock.get(item, 0) + count

    def remove(self, item, count):
        if self.stock.get(item, 0) < count:
            raise ValueError(f"not enough {item}")
        self.stock[item] -= count
