from pricing import add_vat, apply_discount, calc_line_total


class Cart:
    def __init__(self) -> None:
        self.items: list[tuple[str, float, int]] = []

    def add(self, name: str, price: float, quantity: int = 1) -> None:
        if quantity < 1:
            raise ValueError("quantity must be positive")
        self.items.append((name, price, quantity))

    def subtotal(self) -> float:
        return round(sum(calc_line_total(price, quantity) for _, price, quantity in self.items), 2)

    def total(self, discount_percent: float = 0, with_vat: bool = True) -> float:
        amount = apply_discount(self.subtotal(), discount_percent)
        return add_vat(amount) if with_vat else amount
