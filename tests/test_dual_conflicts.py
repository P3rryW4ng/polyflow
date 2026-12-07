"""Exercise conflict handling through public dispatch, workers, Git and unittest."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class LogisticsConflictTests(unittest.TestCase):
    def test_real_git_and_test_paths_with_fixture_roles(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "logistics"
            run = subprocess.run([sys.executable, "-B", str(ROOT / "examples/dual-conflicts/run.py"),
                                  "--output", str(output)], capture_output=True, text=True, timeout=110)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            for name, state in {
                "shared-tests": "dual_subtasks_passed",
                "dependency": "dual_subtasks_passed",
                "dependency-fails": "dependency_failed",
                "content-conflict": "dual_subtasks_passed",
                "conflict-loses-shipping": "regression_failed",
                "conflict-loses-package": "regression_failed",
                "priority-shipping": "dual_subtasks_passed",
                "priority-package": "dual_subtasks_passed",
            }.items():
                self.assertIn(f"{name} {state}", run.stdout)
