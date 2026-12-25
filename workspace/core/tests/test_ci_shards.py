"""How ``scripts/ci_tests.py`` deals the test suite out to the CI jobs.

A file left out of every shard is never run and nothing says so: the jobs are
as green without it.
"""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase


def _load_script():
    path = settings.BASE_DIR / "scripts" / "ci_tests.py"
    spec = importlib.util.spec_from_file_location("ci_tests", path)
    module = importlib.util.module_from_spec(spec)
    # A dataclass looks its own module up while it is being defined.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ci_tests = _load_script()


def _test_files():
    """Every test file as the unittest discovery of a module finds it."""
    root = settings.BASE_DIR
    return {
        ".".join(path.relative_to(root).with_suffix("").parts)
        for path in (root / "workspace").glob("*/**/test*.py")
    }


class PlanTests(SimpleTestCase):
    def _plan(self, suite, shards, jobs=4):
        files = ci_tests.find_test_files(suite)
        return ci_tests.plan(suite, shards, jobs, files, ci_tests.recorded_seconds())

    def test_every_test_file_is_in_exactly_one_shard(self):
        dealt = Counter(
            label
            for suite in ("unit", "e2e")
            for shard in self._plan(suite, 5)
            for process in shard
            for label in process.labels
        )

        self.assertEqual(set(dealt), _test_files())
        self.assertEqual(set(dealt.values()), {1})

    def test_a_module_is_measured_whole_in_one_shard(self):
        """Its coverage floor is about all of its tests."""
        shards = [{p.module for p in shard} for shard in self._plan("unit", 4)]

        self.assertEqual(
            Counter(module for shard in shards for module in shard),
            Counter(ci_tests.find_test_files("unit").keys()),
        )

    def test_every_module_with_tests_has_a_coverage_floor(self):
        self.assertEqual(
            set(ci_tests.COVERAGE_FLOORS), set(ci_tests.find_test_files("unit"))
        )

    def test_a_file_never_timed_is_dealt_as_an_average_one(self):
        files = {"notes": ["fast", "slow", "new"]}
        [shard] = ci_tests.plan("e2e", 1, 2, files, {"fast": 1, "slow": 9, "gone": 50})

        self.assertEqual(
            [(p.labels, p.seconds - ci_tests.STARTUP_SECONDS) for p in shard],
            [(("slow",), 9), (("fast", "new"), 6)],
        )

    def test_more_shards_than_files_leaves_none_out(self):
        shards = ci_tests.plan("e2e", 4, 3, {"notes": ["one", "two"]}, {})

        self.assertEqual(
            sorted(label for shard in shards for p in shard for label in p.labels),
            ["one", "two"],
        )


class RunTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workdir = Path(directory.name)

    def _run(self, *scripts):
        """Run one process per Python source; returns the names that failed and
        what was printed."""
        processes = [
            ci_tests.Process(f"notes {number}", "notes", (source,), 1)
            for number, source in enumerate(scripts, 1)
        ]
        output = io.StringIO()
        with (
            patch.object(
                ci_tests,
                "_command",
                lambda process, *_: [sys.executable, "-c", process.labels[0]],
            ),
            contextlib.redirect_stdout(output),
        ):
            failed = ci_tests.run_shard(processes, "unit", 2, False, self.workdir)
        return [process.name for process, _, _ in failed], output.getvalue()

    def test_a_failing_process_is_reported_with_its_output(self):
        failed, output = self._run(
            "print('OK')", "import sys; print('it broke here'); sys.exit(1)"
        )

        self.assertEqual(failed, ["notes 2"])
        self.assertIn("::error title=Tests failed::notes 2", output)
        self.assertIn("it broke here", output)

    def test_a_stuck_process_is_killed_and_reported_with_its_output(self):
        with patch.object(ci_tests, "STUCK_SECONDS", 2):
            failed, output = self._run(
                "import time; print('stuck here', flush=True); time.sleep(60)"
            )

        self.assertEqual(failed, ["notes 1"])
        self.assertIn("stuck here", output)

    def test_recording_keeps_the_files_of_the_tree_alone(self):
        here = "workspace.core.tests.test_ci_shards"
        (self.workdir / "seconds-core.json").write_text(
            json.dumps({here: 1.234, "workspace.core.tests.test_removed": 5}),
            encoding="utf-8",
        )
        target = self.workdir / "recorded.json"
        target.write_text(
            json.dumps({"workspace.core.tests.test_gone": 9}), encoding="utf-8"
        )
        with (
            patch.object(ci_tests, "SECONDS_FILE", target),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            ci_tests.record(self.workdir)

        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {here: 1.2})
