"""Run each macOS Tk smoke test in a fresh, time-bounded interpreter."""

import functools
import os
import subprocess
import sys
import unittest


_CHILD_TEST = "OFDKIT_NATIVE_TK_CHILD_TEST"


def isolated_on_macos(method):
    @functools.wraps(method)
    def run(test):
        test_id = test.id()
        if sys.platform != "darwin" or os.environ.get(_CHILD_TEST) == test_id:
            return method(test)

        try:
            child = subprocess.run(
                [sys.executable, "-u", "-m", "tests._native_tk", test_id],
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                encoding="utf-8", errors="replace", timeout=45,
            )
        except subprocess.TimeoutExpired:
            test.fail(f"Native Tk smoke test timed out after 45 seconds: {test_id}")
        if child.returncode == 77:
            test.skipTest(child.stdout.splitlines()[0] if child.stdout else "Tk window unavailable")
        if child.returncode:
            test.fail(child.stdout or f"Native Tk smoke test exited with code {child.returncode}")

    return run


if __name__ == "__main__":
    os.environ[_CHILD_TEST] = sys.argv[1]
    suite = unittest.defaultTestLoader.loadTestsFromName(sys.argv[1])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun != 1 or not result.wasSuccessful():
        raise SystemExit(1)
    raise SystemExit(77 if result.skipped else 0)
