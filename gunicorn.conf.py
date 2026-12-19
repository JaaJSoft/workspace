"""Gunicorn settings and hooks for the container image.

Binding, worker count and logging stay on the command line in run.sh; this
file carries what flags cannot express.

The master loads the app once and forks the workers from it (preload_app):
they share its memory until they write to it, so a worker costs what its
requests allocate, not a copy of every module the app imports.

Two things must be in place before the app is imported, so they happen while
gunicorn loads this file, which it does before preloading:

- gevent patches the standard library. Django keeps each request's database
  connection in a threading.local created at import: created before the
  patch, it would be a single connection shared by every request of a worker.
- prometheus_client picks its storage once, when first imported, from
  PROMETHEUS_MULTIPROC_DIR. Every worker is its own process with its own
  values, so a scrape answered by one worker would only report that worker's
  share. In multiprocess mode each worker writes its values to per-pid files
  in that directory and /metrics sums them.
"""

import gc
import glob
import os
import shutil
import sys
import tempfile

MULTIPROC_ENV = "PROMETHEUS_MULTIPROC_DIR"

worker_class = "gevent"
preload_app = True

_created_dir = None


def prepare_metrics_dir(path=None):
    """Give the workers an empty metrics directory before the app loads.

    *path* is the one gunicorn's options name, ahead of the environment's.
    """
    global _created_dir
    path = path or os.environ.get(MULTIPROC_ENV)
    if path:
        # Files left by a previous run would be added to this run's totals.
        os.makedirs(path, exist_ok=True)
        for stale in glob.glob(os.path.join(path, "*.db")):
            os.remove(stale)
        os.environ[MULTIPROC_ENV] = path
    else:
        _created_dir = tempfile.mkdtemp(prefix="prometheus-")
        os.environ[MULTIPROC_ENV] = _created_dir


def metrics_dir_from_options():
    """The metrics directory gunicorn's --env options name, if they name one.

    gunicorn sets those variables after it has loaded this file, just before
    it preloads the app: too late for the directory to be prepared. They are
    read here as gunicorn reads them, from GUNICORN_CMD_ARGS and then from the
    command line, whose list replaces the other.
    """
    from gunicorn.config import Config

    cfg = Config()
    parser = cfg.parser()
    for args in (cfg.get_cmd_args_from_env(), sys.argv[1:]):
        options, _ = parser.parse_known_args(args)
        if options.raw_env is not None:
            cfg.set("raw_env", options.raw_env)
    return cfg.env.get(MULTIPROC_ENV)


def prepare_master():
    from gevent import monkey

    monkey.patch_all()
    prepare_metrics_dir(metrics_dir_from_options())


# The name gunicorn loads its config file under, at start and again on every
# SIGHUP. Only the load at start comes before the app: a reload would empty
# the metrics directory under the running workers. Loaded any other way, by a
# test for instance, the file only defines its hooks.
if __name__ == "__config__" and "workspace" not in sys.modules:
    prepare_master()


def freeze_loaded_app():
    """Take what the process loaded out of the cycle collector's reach.

    A full collection examines every object the collector tracks, and the app
    is some half a million of them: each full collection would hold every
    request of a worker for a fifth of a second. Nearly all of them live as
    long as the process, so they are frozen, never examined again. Examining
    an object also writes to it, so in the master the freeze is what keeps
    the pages the workers share from being copied into each of them, one
    collection at a time.

    The URLconf is imported first, so that every view and serializer is among
    them: Django would import it on the first request, after the freeze.
    Collecting first keeps garbage out of the frozen set, where nothing could
    ever free it.
    """
    from importlib import import_module

    from django.conf import settings

    import_module(settings.ROOT_URLCONF)
    gc.collect()
    gc.freeze()


def when_ready(server):
    """In the master, once the app is loaded and before the first fork.

    The model that detects the type of every upload is loaded here too, so
    that the workers share it: loaded on a worker's first upload, each would
    hold a copy of its own.
    """
    from workspace.files.services.detection import load_model

    load_model()
    freeze_loaded_app()


def post_worker_init(worker):
    """What a worker created between the fork and its first request."""
    freeze_loaded_app()


def child_exit(server, worker):
    # A dead worker's counters stay in the totals; only its live gauges go.
    from prometheus_client import multiprocess

    multiprocess.mark_process_dead(worker.pid)


def on_exit(server):
    if _created_dir:
        shutil.rmtree(_created_dir, ignore_errors=True)
