import unittest

from cart import Cart


class CartTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cart = Cart()
        self.cart.add("book", 50, 2)
        self.cart.add("pen", 25, 4)

    def test_subtotal(self) -> None:
        self.assertEqual(self.cart.subtotal(), 200)

    def test_total_without_discount(self) -> None:
        self.assertEqual(self.cart.total(), 240.0)

    def test_total_with_discount(self) -> None:
        self.assertEqual(self.cart.total(discount_percent=10), 216.0)

    def test_total_without_vat(self) -> None:
        self.assertEqual(self.cart.total(discount_percent=25, with_vat=False), 150.0)

    def test_rejects_bad_quantity(self) -> None:
        with self.assertRaises(ValueError):
            self.cart.add("pencil", 1, 0)
