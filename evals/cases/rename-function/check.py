import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "checks"))

from common import Verdict, arguments, python_sources, run_tests

HIDDEN = """import unittest

from pricing import line_total


class HiddenLineTotalTest(unittest.TestCase):
    def test_line_total(self) -> None:
        self.assertEqual(line_total(19.99, 3), 59.97)
"""

args = arguments()
verdict = Verdict()
sources = python_sources(args.workspace)
leftovers = sorted(name for name, text in sources.items() if "calc_line_total" in text)
verdict.require(not leftovers, f"no calc_line_total left (found in: {leftovers})")
verdict.require("def line_total(" in sources.get("pricing.py", ""), "pricing.py defines line_total")
passed, ran, tail = run_tests(args.workspace)
verdict.require(passed and ran == 8, f"all 8 tests pass (ran {ran})")
passed, ran, tail = run_tests(args.workspace, {"test_hidden_rename.py": HIDDEN})
verdict.require(passed and ran == 9, "a hidden test imports line_total from pricing")
verdict.emit()
