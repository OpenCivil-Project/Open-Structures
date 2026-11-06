"""Run unchanged solid regressions with explicit fixture/logging options.

The optional frame-case fixture selection applies only to that test class's
setup. Other tests keep their usual input selection. Neither model is edited.
"""

import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))


class LoggedStream:
    def __init__(self, console, log):
        self.console = console
        self.log = log

    def write(self, value):
        self.console.write(value)
        self.log.write(value)
        self.flush()
        return len(value)

    def flush(self):
        self.console.flush()
        self.log.flush()


def select_frame_case_fixture():
    module = sys.modules.get("test_solid_frame_case")
    if module is None:
        return None
    test_class = module.ExistingFrameCaseTests
    original_setup = test_class.setUpClass.__func__
    original_exists = Path.exists
    local_model = ROOT / "validation" / "solid_nonlinear" / "nonlinearstatic.mf"

    def fixture_exists(path):
        return False if path == local_model else original_exists(path)

    def fixture_setup(cls):
        # Limit the override to this class's source-file selection. All test
        # methods and every other class retain their original behavior.
        with patch.object(Path, "exists", fixture_exists):
            original_setup(cls)

    return patch.object(test_class, "setUpClass", classmethod(fixture_setup))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", default="test_solid_*.py")
    parser.add_argument("--real-oracle", action="store_true",
                        help="Enable the existing explicit TWO-step real-beam oracle.")
    parser.add_argument("--fixture-case-plan", action="store_true",
                        help="Use the checked-in model for frame-case planning assertions only.")
    parser.add_argument("--log", type=Path, help="Write a UTF-8 log inside this Python process.")
    args = parser.parse_args()
    if args.real_oracle:
        os.environ["OPENCIVIL_SOLID_REAL_PERFORMANCE_ORACLE"] = "1"

    with ExitStack() as stack:
        stream = sys.stdout
        if args.log:
            log = stack.enter_context(args.log.open("w", encoding="utf-8"))
            stream = LoggedStream(stream, log)
        stack.enter_context(redirect_stdout(stream))
        stack.enter_context(redirect_stderr(stream))
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern=args.pattern)
        if args.fixture_case_plan:
            fixture_patch = select_frame_case_fixture()
            if fixture_patch is not None:
                stack.enter_context(fixture_patch)
                print("Frame-case planning class: checked-in solid_existing_beam.mf; local model untouched.")
        result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
