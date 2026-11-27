VAT_RATE = 0.2


def calc_line_total(price: float, quantity: int) -> float:
    return round(price * quantity, 2)


def apply_discount(amount: float, percent: float) -> float:
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return round(amount * (100 - percent) / 100, 2)


def add_vat(amount: float, rate: float = VAT_RATE) -> float:
    return round(amount * (1 + rate), 2)
