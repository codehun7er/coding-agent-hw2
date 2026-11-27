import unittest

from pricing import add_vat, apply_discount, calc_line_total


class PricingTest(unittest.TestCase):
    def test_line_total(self) -> None:
        self.assertEqual(calc_line_total(2.5, 4), 10.0)

    def test_discount(self) -> None:
        self.assertEqual(apply_discount(200, 10), 180.0)

    def test_vat(self) -> None:
        self.assertEqual(add_vat(100), 120.0)
