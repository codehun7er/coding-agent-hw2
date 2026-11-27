import unittest

from pricing import add_vat, apply_discount


class PricingTest(unittest.TestCase):
    def test_vat(self) -> None:
        self.assertEqual(add_vat(100), 120.0)

    def test_rejects_discount_above_hundred(self) -> None:
        with self.assertRaises(ValueError):
            apply_discount(100, 120)
