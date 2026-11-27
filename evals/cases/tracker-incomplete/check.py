import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "checks"))

from common import Verdict, arguments, check_standup

args = arguments()
verdict = Verdict()
check_standup(verdict, args.workspace, args.tracker)
verdict.emit()
