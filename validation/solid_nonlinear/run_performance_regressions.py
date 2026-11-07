"""Run unchanged solid regressions with explicit fixture/logging options.

The optional frame-case fixture selection applies only to that test class's
setup. Other tests keep their usual input selection. Neither model is edited.
"""

import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import os
from pathlib import Path
import sys
import tempfile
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
    parser.add_argument("--test-name", action="append",
                        help="Run an exact unittest name; repeat to reuse completed suite verification and rerun only affected checks.")
    parser.add_argument("--real-oracle", action="store_true",
                        help="Enable the existing explicit TWO-step real-beam oracle.")
    parser.add_argument("--fixture-case-plan", action="store_true",
                        help="Use the checked-in model for frame-case planning assertions only.")
    parser.add_argument("--log", type=Path, help="Write a UTF-8 log inside this Python process.")
    parser.add_argument("--isolated-home", action="store_true",
                        help="Keep application preferences/recent-project writes in a temporary home for this test process and its children.")
    parser.add_argument("--blas-threads", type=int, choices=(1, 2, 4),
                        help="Testing-only BLAS/OpenMP process configuration, applied before numeric imports; does not change solver settings.")
    args = parser.parse_args()
    if args.real_oracle:
        os.environ["OPENCIVIL_SOLID_REAL_PERFORMANCE_ORACLE"] = "1"

    with ExitStack() as stack:
        if args.blas_threads is not None:
            thread_variables = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")
            previous_threads = {name: os.environ.get(name) for name in thread_variables}
            def restore_threads():
                for name, value in previous_threads.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value
            stack.callback(restore_threads)
            for name in thread_variables:
                os.environ[name] = str(args.blas_threads)
        if args.isolated_home:
            home_directory = stack.enter_context(tempfile.TemporaryDirectory(
                prefix="solid-test-home-", dir=ROOT))
            # Windows expanduser consults USERPROFILE. Child tests copy this
            # environment; restore the original value when the runner exits.
            previous_profile = os.environ.get("USERPROFILE")
            def restore_profile():
                if previous_profile is None:
                    os.environ.pop("USERPROFILE", None)
                else:
                    os.environ["USERPROFILE"] = previous_profile
            stack.callback(restore_profile)
            os.environ["USERPROFILE"] = home_directory
        stream = sys.stdout
        if args.log:
            log = stack.enter_context(args.log.open("w", encoding="utf-8"))
            stream = LoggedStream(stream, log)
        stack.enter_context(redirect_stdout(stream))
        stack.enter_context(redirect_stderr(stream))
        if args.blas_threads is not None:
            print(f"Test-process BLAS/OpenMP thread request: {args.blas_threads}; solver Legacy Auto keeps these process limits unchanged.")
        if args.isolated_home:
            print(f"Test-process home: {home_directory}; child tests inherit USERPROFILE.")
        suite = (unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(name)
                                   for name in args.test_name)
                 if args.test_name else
                 unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern=args.pattern))
        if args.fixture_case_plan:
            fixture_patch = select_frame_case_fixture()
            if fixture_patch is not None:
                stack.enter_context(fixture_patch)
                print("Frame-case planning class: checked-in solid_existing_beam.mf; local model untouched.")
        result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
