"""Hooks in gunicorn.conf.py."""

import gc
import json
import os
import runpy
import subprocess
import sys
import tempfile
import weakref
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase

CONF_PATH = Path(settings.BASE_DIR) / "gunicorn.conf.py"
ENV = "PROMETHEUS_MULTIPROC_DIR"


class GunicornConfTests(SimpleTestCase):
    """The metrics of every worker stay coherent with one another."""

    def setUp(self):
        self.conf = runpy.run_path(str(CONF_PATH))
        self.server = SimpleNamespace()
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(ENV, None)

    def _operator_dir(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_without_a_directory_one_is_created_for_the_workers(self):
        self.conf["prepare_metrics_dir"]()
        path = Path(os.environ[ENV])
        self.addCleanup(self.conf["on_exit"], self.server)
        self.assertTrue(path.is_dir())
        self.assertEqual(list(path.iterdir()), [])

    def test_the_created_directory_is_removed_on_exit(self):
        self.conf["prepare_metrics_dir"]()
        path = Path(os.environ[ENV])
        self.conf["on_exit"](self.server)
        self.assertFalse(path.exists())

    def test_an_operator_directory_is_emptied_of_a_previous_run(self):
        path = self._operator_dir()
        (path / "counter_7.db").write_bytes(b"stale")
        (path / "notes.txt").write_text("not ours", encoding="utf-8")
        os.environ[ENV] = str(path)

        self.conf["prepare_metrics_dir"]()

        self.assertEqual(os.environ[ENV], str(path))
        self.assertEqual(sorted(p.name for p in path.iterdir()), ["notes.txt"])

    def test_an_operator_directory_survives_exit(self):
        path = self._operator_dir()
        os.environ[ENV] = str(path)
        self.conf["prepare_metrics_dir"]()
        self.conf["on_exit"](self.server)
        self.assertTrue(path.is_dir())

    def test_a_dead_worker_keeps_its_counters_and_loses_its_live_gauges(self):
        path = self._operator_dir()
        os.environ[ENV] = str(path)
        (path / "counter_42.db").write_bytes(b"")
        (path / "gauge_livesum_42.db").write_bytes(b"")
        (path / "gauge_livesum_43.db").write_bytes(b"")

        self.conf["child_exit"](self.server, SimpleNamespace(pid=42))

        self.assertEqual(
            sorted(p.name for p in path.iterdir()),
            ["counter_42.db", "gauge_livesum_43.db"],
        )

    def test_loading_the_config_leaves_prometheus_client_unimported(self):
        # The master imports this file before it loads the app; importing
        # prometheus_client there would fix in-memory storage for every worker.
        probe = (
            "import runpy, sys; runpy.run_path(sys.argv[1]); "
            "print('prometheus_client' in sys.modules)"
        )
        out = subprocess.run(
            [sys.executable, "-c", probe, str(CONF_PATH)],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(out.stdout.strip(), "False")


LOADED_BY_GUNICORN = """
import json, os, sys
from gunicorn.app.base import Application
conf = Application.get_config_from_filename(None, sys.argv[1])
from gevent import local, monkey
import django
django.setup()
from django.db import connections
print(json.dumps({
    "preload_app": conf["preload_app"],
    "metrics_dir": os.path.isdir(os.environ.get("PROMETHEUS_MULTIPROC_DIR", "")),
    "patched": monkey.is_module_patched("threading") and monkey.is_module_patched("socket"),
    "greenlet_local_connections": isinstance(connections._connections._storage, local.local),
}))
conf["on_exit"](None)
"""


RELOADED_BY_GUNICORN = """
import json, os, pathlib, sys
from gunicorn.app.base import Application
conf = Application.get_config_from_filename(None, sys.argv[1])
import django
django.setup()
written = pathlib.Path(os.environ["PROMETHEUS_MULTIPROC_DIR"]) / "counter_42.db"
written.write_bytes(b"")
# What a SIGHUP does: gunicorn loads the file again, the app still running.
Application.get_config_from_filename(None, sys.argv[1])
print(json.dumps(written.exists()))
conf["on_exit"](None)
"""


LOADED_WITH_OPTIONS = """
import json, os, sys
from gunicorn.app.base import Application
conf = Application.get_config_from_filename(None, sys.argv[1])
print(json.dumps(os.environ.get("PROMETHEUS_MULTIPROC_DIR")))
conf["on_exit"](None)
"""


class LoadedByGunicornTests(SimpleTestCase):
    """What the master needs in place before it preloads the app."""

    def _run(self, script, *argv, extra_env=None):
        env = {
            k: v for k, v in os.environ.items() if k not in (ENV, "GUNICORN_CMD_ARGS")
        }
        env["DJANGO_SETTINGS_MODULE"] = "workspace.settings"
        env |= extra_env or {}
        result = subprocess.run(
            [sys.executable, "-c", script, str(CONF_PATH), *argv],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        return json.loads(result.stdout.strip().splitlines()[-1])

    def _directory(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_a_reload_keeps_the_values_the_workers_wrote(self):
        self.assertTrue(self._run(RELOADED_BY_GUNICORN))

    def test_the_directory_gunicorn_cmd_args_names_is_the_one_prepared(self):
        # gunicorn sets its --env variables after loading the file, too late
        # for this one: the directory it names must be prepared all the same.
        path = self._directory() / "metrics"
        path.mkdir()
        (path / "counter_7.db").write_bytes(b"stale")
        (path / "notes.txt").write_text("not ours", encoding="utf-8")

        prepared = self._run(
            LOADED_WITH_OPTIONS,
            extra_env={"GUNICORN_CMD_ARGS": f"--workers 2 --env {ENV}={path}"},
        )

        self.assertEqual(prepared, str(path))
        self.assertEqual(sorted(p.name for p in path.iterdir()), ["notes.txt"])

    def test_the_directory_the_command_line_names_is_created(self):
        path = self._directory() / "metrics"

        prepared = self._run(LOADED_WITH_OPTIONS, "--env", f"{ENV}={path}", "app:app")

        self.assertEqual(prepared, str(path))
        self.assertTrue(path.is_dir())

    def test_the_command_line_wins_over_gunicorn_cmd_args(self):
        root = self._directory()

        prepared = self._run(
            LOADED_WITH_OPTIONS,
            "--env",
            f"{ENV}={root / 'command-line'}",
            extra_env={"GUNICORN_CMD_ARGS": f"--env {ENV}={root / 'cmd-args'}"},
        )

        self.assertEqual(prepared, str(root / "command-line"))

    def test_the_file_prepares_the_master_before_the_app_loads(self):
        seen = self._run(LOADED_BY_GUNICORN)
        self.assertEqual(
            seen,
            {
                "preload_app": True,
                "metrics_dir": True,
                "patched": True,
                # Created unpatched, Django's per-thread storage would hand
                # every request of a worker the same database connection.
                "greenlet_local_connections": True,
            },
        )

    def test_loaded_any_other_way_the_file_patches_nothing(self):
        probe = (
            "import runpy, sys; runpy.run_path(sys.argv[1]); "
            "from gevent import monkey; print(monkey.is_module_patched('threading'))"
        )
        out = subprocess.run(
            [sys.executable, "-c", probe, str(CONF_PATH)],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(out.stdout.strip(), "False")


class _Node:
    """An object the cycle collector tracks, which a weak reference can watch."""


VIEW_AFTER_THE_FREEZE = """
import gc, json, runpy, sys
import django
django.setup()
from workspace.wsgi import application
conf = runpy.run_path(sys.argv[1])
modules_before = set(sys.modules)
conf[sys.argv[2]](None)
from django.urls import resolve
view = resolve("/api/v1/users/me").func
tracked = any(obj is view for obj in gc.get_objects())
print(json.dumps({"tracked": tracked, "imported_urlconf": "workspace.urls" not in modules_before}))
"""


MODEL_AFTER_WHEN_READY = """
import json, runpy, sys
import django
django.setup()
from workspace.wsgi import application
from workspace.files.services import detection
conf = runpy.run_path(sys.argv[1])
conf["when_ready"](None)
print(json.dumps(detection._magika is not None))
"""


class FreezeTests(SimpleTestCase):
    """The master, then each worker, take what they loaded out of the cycle
    collector's reach."""

    HOOKS = ("when_ready", "post_worker_init")

    def setUp(self):
        self.conf = runpy.run_path(str(CONF_PATH))
        self.addCleanup(gc.unfreeze)

    def test_what_the_process_loaded_is_frozen(self):
        for hook in self.HOOKS:
            with self.subTest(hook=hook):
                gc.unfreeze()
                frozen_before = gc.get_freeze_count()
                self.conf[hook](SimpleNamespace())
                self.assertGreater(gc.get_freeze_count(), frozen_before)

    def test_garbage_is_collected_rather_than_frozen(self):
        for hook in self.HOOKS:
            with self.subTest(hook=hook):
                node = _Node()
                node.cycle = node
                collected = weakref.ref(node)
                del node

                self.conf[hook](SimpleNamespace())

                self.assertIsNone(collected())

    def test_the_master_loads_the_detection_model_before_the_fork(self):
        # Every upload runs it: loaded on a worker's first upload, each
        # worker would hold a copy of its own.
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "workspace.settings"}
        result = subprocess.run(
            [sys.executable, "-c", MODEL_AFTER_WHEN_READY, str(CONF_PATH)],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
        self.assertEqual(result.stdout.strip().splitlines()[-1], "true")

    def test_the_views_are_imported_before_the_freeze(self):
        # Django imports the URLconf on the first request: frozen at boot
        # without it, every view would stay with the collector, and the
        # master would load it after the fork, once in every worker.
        env = {**os.environ, "DJANGO_SETTINGS_MODULE": "workspace.settings"}
        for hook in self.HOOKS:
            with self.subTest(hook=hook):
                result = subprocess.run(
                    [sys.executable, "-c", VIEW_AFTER_THE_FREEZE, str(CONF_PATH), hook],
                    cwd=settings.BASE_DIR,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=True,
                )
                seen = json.loads(result.stdout.strip().splitlines()[-1])
                self.assertEqual(seen, {"tracked": False, "imported_urlconf": True})
