"""Project test runner.

``MEDIA_ROOT`` defaults to ``BASE_DIR``, so a test that saves file content
writes real blobs into the checkout, under ``files/users/<username>/``, and
nothing removes them afterwards. The runner owns the media root for the whole
session; a test class needs one of its own only when it reads the tree back
(``workspace.common.tests.media``).

It also arms the full-row-write guard over ``File``, the model the app mutates
from the most places at once, and over the models whose lifecycle state is
written by a request and a worker at the same time (``GUARDED_LIFECYCLE_MODELS``).
``workspace.common.tests.row_writes`` explains what it catches and why nothing
else can.

With ``WORKSPACE_TEST_STORAGE=s3`` every blob of the run goes to a bucket of
its own instead (``workspace.common.tests.s3``).

And it opens preview modules to everyone. Fixture users are regular users, and
under the production audience (``staff``) a preview module refuses every
request they make, so its own tests would test nothing but the refusal. The
tests of the audience itself override the setting back.

Each test starts on empty event logs and an empty cache. Without Redis a
process keeps both in memory (``workspace.core.event_log``, ``LocMemCache``),
where they outlive a test, and user ids repeat from one test to the next: a
test reading what a user was told would find what the previous one queued,
and one reading a figure cached for a user would find the previous one's.

The vault's test algorithms (``VAULT_TEST_SUITES``) are enabled suite-wide
too, so the dispatch they exist to prove is exercised by every test. Unlike the
settings above they never go through the environment: a subprocess a test
starts (``manage.py migrate``, a gunicorn boot) would inherit the switch without
the runner marker, and vault.E002 would refuse to start it.

The test database starts from a copy of the one an earlier run migrated
(``workspace.test_database``), unless a migration changed since.

With ``WORKSPACE_TEST_TIMINGS=<path>`` the run writes there how many seconds
each test file took, which is what ``scripts/ci_tests.py`` balances CI on.
"""

import json
import os
import shutil
import tempfile
import time
from collections import Counter

from django.test.runner import DiscoverRunner, ParallelTestSuite, _init_worker
from django.test.utils import override_settings

VAULT_TEST_SWITCHES = {"VAULT_TEST_SUITES": True, "VAULT_TEST_RUNNER_ACTIVE": True}

# Rows whose status, claim token or trash stamp is written by several actors at
# once - a request, a Celery worker, a dispatcher. A full-row save on one of
# them republishes the state it was loaded in, which is how a cancel came back
# as COMPLETED and a fired one-shot came back active.
GUARDED_LIFECYCLE_MODELS = (
    "ai.AITask",
    "ai.AgentGoal",
    "ai.ScheduledMessage",
    "calendar.Poll",
    "chat.Message",
    "imports.ImportJob",
    "mail.MailAccount",
    "mail.MailFolder",
    "photos.Face",
    "projects.Sprint",
    "projects.Task",
    "vault.VaultEntry",
)


def make_worker_media_root(session_root):
    """Return this process's own subdirectory of the session media root.

    Django clones the database per worker but never the media tree, and
    storage paths are built from fixture names that repeat across test classes
    (``files/users/alice/...``, ``files/groups/Team/...``). Two workers would
    otherwise write and delete the same blobs, and unlike a transaction
    nothing rolls a file write back.
    """
    worker_root = os.path.join(session_root, f"worker-{os.getpid()}")
    os.makedirs(worker_root, exist_ok=True)
    return worker_root


# Labels the guard watches in this process. A worker started by fork inherits
# both the receivers and this set, one started by forkserver or spawn neither.
_armed_labels = set()


def armed_row_write_guards():
    """The ``app.Model`` labels the full-row-write guard watches here."""
    return frozenset(_armed_labels)


def arm_row_write_guards():
    """Arm the full-row-write guard in this process, once.

    Called by the parent and again by every ``--parallel`` worker: a signal
    receiver does not survive the forkserver start method, which builds the
    worker from a fresh import, so a guard armed only in the parent is off
    exactly where the tests run.
    """
    if _armed_labels:
        return
    # Imported here rather than at module scope: the runner is built before
    # the app registry is ready, and this reaches for models.
    from django.apps import apps

    from workspace.common.tests.row_writes import guard_full_row_writes
    from workspace.files.models import File

    guard_full_row_writes(
        # File.save() forwards every caller's save to the signal;
        # naming it here keeps the blame on whoever asked for one.
        File,
        forwarded_by=("workspace/files/models.py:save",),
    )
    for label in GUARDED_LIFECYCLE_MODELS:
        guard_full_row_writes(apps.get_model(label))
    _armed_labels.update({File._meta.label, *GUARDED_LIFECYCLE_MODELS})


def forbid_model_requests():
    """Make a test that reaches a real model fail instead of calling out.

    A test answers the model with a scripted one (``workspace/ai/tests/agents.py``);
    one that forgot would otherwise send its fixtures to whatever backend
    the environment configures.
    """
    from pydantic_ai import models

    models.ALLOW_MODEL_REQUESTS = False


def start_tests_on_empty_memory():
    """Empty the in-memory event logs and caches before each test of this
    process, once. A log or a cache on Redis is left alone: the run does not
    own that server.

    Called by the parent and again by every ``--parallel`` worker, like the
    row-write guard.
    """
    from django.test import SimpleTestCase

    run = SimpleTestCase._setup_and_call
    if getattr(run, "empties_memory", False):
        return

    def _setup_and_call(self, result, debug=False):
        from django.core.cache import caches
        from django.core.cache.backends.locmem import LocMemCache

        from workspace.core.event_log import MemoryEventLog, get_event_log

        log = get_event_log()
        if isinstance(log, MemoryEventLog):
            log.clear()
        for cache in caches.all():
            if isinstance(cache, LocMemCache):
                cache.clear()
        return run(self, result, debug)

    _setup_and_call.empties_memory = True
    SimpleTestCase._setup_and_call = _setup_and_call


def _init_worker_with_media_root(counter, *args, **kwargs):
    _init_worker(counter, *args, **kwargs)
    arm_row_write_guards()
    forbid_model_requests()
    start_tests_on_empty_memory()
    # Under spawn and forkserver ``_init_worker`` has just re-imported the
    # settings from the environment, so the override has to follow it.
    worker_root = make_worker_media_root(os.environ["MEDIA_ROOT"])
    override_settings(MEDIA_ROOT=worker_root, **VAULT_TEST_SWITCHES).enable()
    from workspace.common.tests.s3 import ON_OBJECT_STORAGE, session_storages

    if ON_OBJECT_STORAGE:
        # One prefix of the run's bucket per worker, as one directory per
        # worker on a disk.
        override_settings(STORAGES=session_storages(f"worker-{os.getpid()}")).enable()


class MediaRootParallelTestSuite(ParallelTestSuite):
    init_worker = _init_worker_with_media_root


def time_test_files(result_class, seconds):
    """``result_class``, adding to ``seconds`` what each test file takes.

    A test is charged everything since the previous one ended, so a file pays
    for the fixtures and the browser its classes set up. Meaningless under
    ``--parallel``, where the results of several workers reach one process.
    """

    class TimedResult(result_class):
        def startTestRun(self):
            super().startTestRun()
            self._last_end = time.perf_counter()

        def stopTest(self, test):
            super().stopTest(test)
            now = time.perf_counter()
            seconds[type(test).__module__] += now - self._last_end
            self._last_end = now

    return TimedResult


class MediaRootTestRunner(DiscoverRunner):
    """Points ``MEDIA_ROOT`` at a throwaway directory for the whole run."""

    parallel_test_suite = MediaRootParallelTestSuite

    def setup_databases(self, **kwargs):
        from django.db import connection

        from workspace.test_database import create_databases

        create = super().setup_databases
        if self.keepdb:
            return create(**kwargs)

        def create_with(keepdb):
            self.keepdb = keepdb
            try:
                return create(**kwargs)
            finally:
                self.keepdb = False

        return create_databases(create_with, connection, kwargs.get("aliases"))

    def get_resultclass(self):
        result_class = super().get_resultclass()
        if not os.environ.get("WORKSPACE_TEST_TIMINGS"):
            return result_class
        self._file_seconds = Counter()
        return time_test_files(
            result_class or self.test_runner.resultclass, self._file_seconds
        )

    def run_suite(self, suite, **kwargs):
        result = super().run_suite(suite, **kwargs)
        if path := os.environ.get("WORKSPACE_TEST_TIMINGS"):
            seconds = {name: round(s, 2) for name, s in self._file_seconds.items()}
            with open(path, "w", encoding="utf-8") as output:
                json.dump(seconds, output, indent=1, sort_keys=True)
        return result

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        arm_row_write_guards()
        forbid_model_requests()
        start_tests_on_empty_memory()

        self._media_root = tempfile.mkdtemp(prefix="workspace-test-media-")
        # Derived from MEDIA_ROOT when the settings load, so it does not
        # follow the override on its own.
        upload_temp_dir = os.path.join(self._media_root, "tmp", "uploads")
        os.makedirs(upload_temp_dir)
        self._restore_settings = [
            _override_from_env("MEDIA_ROOT", self._media_root),
            _override_from_env("FILE_UPLOAD_TEMP_DIR", upload_temp_dir),
            _override_from_env("PREVIEW_VISIBILITY", "all"),
        ]
        vault_switches = override_settings(**VAULT_TEST_SWITCHES)
        vault_switches.enable()
        self._restore_settings.append(vault_switches.disable)
        from workspace.common.tests.s3 import ON_OBJECT_STORAGE, use_session_bucket

        if ON_OBJECT_STORAGE:
            self._restore_settings.append(use_session_bucket())

    def teardown_test_environment(self, **kwargs):
        for restore in reversed(self._restore_settings):
            restore()
        shutil.rmtree(self._media_root, ignore_errors=True)
        super().teardown_test_environment(**kwargs)


def _override_from_env(name, value):
    """Set a setting the settings module reads from the environment.

    --parallel workers re-import settings from scratch (the default start
    method is no longer fork), so override_settings alone would not reach
    them. Both halves are needed: the env var for processes that import
    settings after this point, override_settings for the current one.
    Returns the function that undoes both.
    """
    previous = os.environ.get(name)
    os.environ[name] = value
    override = override_settings(**{name: value})
    override.enable()

    def restore():
        override.disable()
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous

    return restore
