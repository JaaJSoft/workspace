"""The agent evals (scripts/agent_evals.py) start.

They run on a real model, so never in CI: nothing else there would notice that
the script no longer loads.
"""

import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "agent_evals.py"


class AgentEvalsTests(SimpleTestCase):
    def test_the_script_loads_on_its_own(self):
        # A process of its own: here the apps are already loaded.
        shown = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True
        )

        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("--effort", shown.stdout)
