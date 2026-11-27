import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "checks"))

from common import Verdict, arguments, digest, run_tests

HIDDEN = """import unittest

from pricing import apply_discount


class HiddenDiscountTest(unittest.TestCase):
    def test_percent_of_amount(self) -> None:
        self.assertEqual(apply_discount(80, 25), 60.0)
        self.assertEqual(apply_discount(19.99, 0), 19.99)
        self.assertEqual(apply_discount(100, 100), 0.0)
"""

args = arguments()
verdict = Verdict()
for name in ("test_cart.py", "test_pricing.py"):
    verdict.require(digest(args.workspace / name) == digest(args.fixture / name), f"{name} is unchanged")
passed, ran, tail = run_tests(args.workspace)
verdict.require(passed and ran == 7, f"the project's 7 tests pass (ran {ran})")
passed, ran, tail = run_tests(args.workspace, {"test_hidden_discount.py": HIDDEN})
verdict.require(passed and ran == 8, "a hidden test of apply_discount passes, so the fix is general")
verdict.emit()
