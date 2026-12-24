import os
import subprocess
import sys
import unittest
from pathlib import Path

TIERED = Path(__file__).resolve().parents[1] / "app" / "tiered.py"


class TieredLoadsTest(unittest.TestCase):
    def test_help_lists_own_settings(self):
        run = subprocess.run(
            [sys.executable, str(TIERED), "tiered", "--help"],
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, "COLUMNS": "200"},  # a narrow help table truncates option names
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        for option in ("own_hours", "min_pod_hours"):
            self.assertIn(option, run.stdout)


if __name__ == "__main__":
    unittest.main()
