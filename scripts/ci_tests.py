#!/usr/bin/env python3
"""Run one shard of the Django or E2E tests, several processes at a time.

    python scripts/ci_tests.py unit --shard 1/3
    python scripts/ci_tests.py e2e --shard 2/8
    python scripts/ci_tests.py unit --module files --no-coverage

The test files are found in the tree and dealt out by how long each took when
``ci_test_seconds.json`` was last recorded, so that shards end together. Every
shard works out the same split on its own and takes its part: a file lands in
exactly one, whatever its name, and one recorded nowhere yet counts as an
average file.

Each process is an ordinary ``manage.py test <files>`` with a database, a media
root and ports of its own. It is printed with its output when it fails.

``unit`` keeps a module whole in one shard and measures it from its own tests
only, since that is what its coverage floor is about: the floors are below.

To record the timings again, from the artifacts of a run on main:

    gh run download <run id> --pattern 'test-seconds-*' --dir /tmp/seconds
    python scripts/ci_tests.py record /tmp/seconds
"""

import argparse
import importlib.util
import json
import math
import os
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECONDS_FILE = ROOT / "scripts" / "ci_test_seconds.json"
REPORTS = ROOT / ".cache" / "ci-tests"

# Line and branch coverage each module keeps, from its own tests: rounded down
# to a multiple of 5 and at least 3 points below what was measured, to absorb
# flakiness. Raise one after adding tests, never lower it.
COVERAGE_FLOORS = {
    "ai": 55,
    "calendar": 75,
    "chat": 55,
    "common": 75,
    "core": 45,
    "dashboard": 95,
    "files": 65,
    "imports": 90,
    "mail": 55,
    "notes": 45,
    "notifications": 80,
    "people": 90,
    "photos": 95,
    "projects": 85,
    "users": 85,
    "vault": 95,
}

# What a process costs before its first test: Django, the app and its test
# files imported, the test database copied.
STARTUP_SECONDS = 8
# A module is cut in processes of about this long. Shorter ones spend their
# time starting, longer ones leave cores idle while the last one ends.
PROCESS_SECONDS = 60
# A process still running then is stuck. Killed before the job's own timeout,
# it leaves the output that says where.
STUCK_SECONDS = 600


@dataclass(frozen=True)
class Process:
    """One ``manage.py test`` to run: its test files, as dotted labels."""

    name: str
    module: str
    labels: tuple
    seconds: float


def find_test_files(suite, root=ROOT):
    """The labels of every test file of a suite, by module."""
    found = defaultdict(list)
    for path in sorted((root / "workspace").glob("*/**/test_*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        is_e2e = parts[2:4] == ("tests", "e2e")
        if is_e2e == (suite == "e2e"):
            found[parts[1]].append(".".join(parts))
    return dict(found)


def recorded_seconds():
    return json.loads(SECONDS_FILE.read_text(encoding="utf-8"))


def _deal(weights, count):
    """Deal ``{key: seconds}`` into ``count`` hands of about the same length.

    The longest first, each to the lightest hand, ties broken by name: the
    result depends on nothing but the arguments.
    """
    hands = [[] for _ in range(count)]
    loads = [0.0] * count
    for key, seconds in sorted(weights.items(), key=lambda item: (-item[1], item[0])):
        lightest = loads.index(min(loads))
        hands[lightest].append(key)
        loads[lightest] += seconds
    return hands


def _cut(name, module, weights, count):
    """The files of ``weights`` as ``count`` processes, or one per file."""
    hands = _deal(weights, min(count, len(weights)))
    return [
        Process(
            name=name if len(hands) == 1 else f"{name} {number}/{len(hands)}",
            module=module,
            labels=tuple(sorted(hand)),
            seconds=STARTUP_SECONDS + sum(weights[label] for label in hand),
        )
        for number, hand in enumerate(hands, 1)
    ]


def plan(suite, shards, jobs, files, recorded):
    """The processes of each shard, the longest first."""
    known = [
        recorded[label]
        for labels in files.values()
        for label in labels
        if label in recorded
    ]
    average = statistics.median(known) if known else 1.0
    weights = {
        module: {label: recorded.get(label, average) for label in labels}
        for module, labels in files.items()
    }
    if suite == "e2e":
        # No coverage to keep per module: any file goes anywhere.
        everything = {k: s for module in weights.values() for k, s in module.items()}
        dealt = _deal(everything, shards)
        result = [
            _cut(f"e2e {number}", "e2e", {k: everything[k] for k in hand}, jobs)
            for number, hand in enumerate(dealt, 1)
        ]
    else:
        modules = {}
        for module, labels in weights.items():
            count = max(1, math.ceil(sum(labels.values()) / PROCESS_SECONDS))
            modules[module] = _cut(module, module, labels, count)
        load = {m: sum(p.seconds for p in cut) for m, cut in modules.items()}
        result = [[p for m in hand for p in modules[m]] for hand in _deal(load, shards)]
    return [sorted(shard, key=lambda p: (-p.seconds, p.name)) for shard in result]


def _command(process, coverage, workdir):
    command = [sys.executable]
    if coverage:
        data = workdir / f"coverage.{process.module}"
        command += ["-m", "coverage", "run", f"--data-file={data}"]
    return [*command, "manage.py", "test", *process.labels, "--noinput", "-v", "2"]


def _run(process, suite, coverage, workdir):
    slug = process.name.replace(" ", "-").replace("/", "-of-")
    environment = {
        **os.environ,
        "PYTHONUNBUFFERED": "1",
        "WORKSPACE_TEST_TIMINGS": str(workdir / f"seconds-{slug}.json"),
    }
    if suite == "e2e":
        environment |= {
            "E2E": "1",
            "E2E_DATABASE": str(workdir / f"{slug}.sqlite3"),
        }
    log = workdir / f"{slug}.log"
    started = time.monotonic()
    with log.open("wb") as output:
        try:
            status = subprocess.run(
                _command(process, coverage, workdir),
                cwd=ROOT,
                env=environment,
                stdout=output,
                stderr=subprocess.STDOUT,
                timeout=STUCK_SECONDS,
            ).returncode
        except subprocess.TimeoutExpired:
            status = f"killed after {STUCK_SECONDS}s"
    return process, status, time.monotonic() - started, log


def _summary_line(log):
    """What unittest says it ran, for the overview."""
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    ran = next(
        (line for line in reversed(lines) if line.startswith("Ran ")), "ran nothing"
    )
    outcome = next(
        (line for line in reversed(lines) if line.startswith(("OK", "FAILED"))), ""
    )
    return f"{ran} {outcome}".strip()


def _migrate_once():
    """Save the migrated test database before the processes start, which would
    otherwise each migrate their own."""
    # Loaded by path: the package it is in imports the whole Celery app.
    spec = importlib.util.spec_from_file_location(
        "test_database", ROOT / "workspace" / "test_database.py"
    )
    test_database = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(test_database)
    if test_database.saved_database().is_file():
        return
    label = "workspace.core.tests.test_runner_environment.MigratedDatabaseTests"
    subprocess.run(
        [sys.executable, "manage.py", "test", label, "--noinput", "-v", "1"],
        cwd=ROOT,
        env={**os.environ, "E2E": ""},
        check=True,
    )


def run_shard(processes, suite, jobs, coverage, workdir):
    """Run the processes, ``jobs`` at a time. Returns the failed ones."""
    failed = []
    with ThreadPoolExecutor(jobs) as pool:
        for process, status, elapsed, log in pool.map(
            lambda p: _run(p, suite, coverage, workdir), processes
        ):
            print(
                f"{'ok  ' if status == 0 else 'FAIL'} {process.name:18} "
                f"{elapsed:6.1f}s (planned {process.seconds:.0f}s)  {_summary_line(log)}",
                flush=True,
            )
            if status == 0:
                _print_group(f"Output of {process.name}", log)
            else:
                failed.append((process, status, log))
    for process, status, log in failed:
        print(
            f"::error title=Tests failed::{process.name}: {_summary_line(log)} ({status})"
        )
        print(log.read_text(encoding="utf-8", errors="replace"))
        print(
            f"Run it alone:\n{shlex.join(['uv', 'run', 'python', *_command(process, False, workdir)[1:]])}"
        )
    return failed


def _print_group(title, log):
    print(f"::group::{title}")
    print(log.read_text(encoding="utf-8", errors="replace"))
    print("::endgroup::", flush=True)


def check_coverage(modules, workdir):
    """Hold each module to its floor. Returns the modules below theirs."""
    below = []
    for module in sorted(modules):
        data = f"--data-file={workdir / f'coverage.{module}'}"
        coverage = [sys.executable, "-m", "coverage"]
        subprocess.run([*coverage, "combine", "-q", data], cwd=ROOT, check=True)
        print(f"::group::Coverage of {module}", flush=True)
        status = subprocess.run(
            [
                *(*coverage, "report", data),
                f"--include=workspace/{module}/*",
                f"--fail-under={COVERAGE_FLOORS[module]}",
            ],
            cwd=ROOT,
        ).returncode
        print("::endgroup::", flush=True)
        if status != 0:
            print(
                f"::error title=Coverage::{module} is below its floor of {COVERAGE_FLOORS[module]}%"
            )
            below.append(module)
    return below


def _merge_seconds(directory):
    merged = {}
    for path in sorted(Path(directory).rglob("seconds-*.json")):
        merged |= json.loads(path.read_text(encoding="utf-8"))
    return merged


def record(directory):
    """Rewrite the recorded seconds from the ones a run left."""
    measured = _merge_seconds(directory)
    known = {
        label
        for suite in ("unit", "e2e")
        for labels in find_test_files(suite).values()
        for label in labels
    }
    seconds = {
        label: round(value, 1)
        for label, value in {**recorded_seconds(), **measured}.items()
        if label in known
    }
    SECONDS_FILE.write_text(
        json.dumps(seconds, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"{len(measured)} files measured, {len(seconds)} recorded, {len(known)} in the tree"
    )


def _shard(value):
    index, _, count = value.partition("/")
    if not (index.isdecimal() and count.isdecimal() and 1 <= int(index) <= int(count)):
        raise argparse.ArgumentTypeError(
            "a shard is written index/count, 1/3 being the first"
        )
    return int(index), int(count)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    commands = parser.add_subparsers(dest="suite", required=True)
    for suite, jobs in (("unit", 4), ("e2e", 3)):
        command = commands.add_parser(suite)
        command.add_argument("--shard", type=_shard, default=(1, 1))
        command.add_argument(
            "--jobs", type=int, default=jobs, help="processes at a time"
        )
        command.add_argument("--module", action="append", help="only these modules")
        command.add_argument("--no-coverage", action="store_true")
        command.add_argument(
            "--list", action="store_true", help="print the plan and stop"
        )
    commands.add_parser("record").add_argument("directory")
    commands.add_parser("database", help="save the migrated test database and stop")
    options = parser.parse_args(argv)
    if options.suite == "record":
        record(options.directory)
        return 0
    if options.suite == "database":
        _migrate_once()
        return 0

    files = find_test_files(options.suite)
    if options.module:
        files = {module: files[module] for module in options.module}
    index, count = options.shard
    shards = plan(options.suite, count, options.jobs, files, recorded_seconds())
    if options.list:
        for number, shard in enumerate(shards, 1):
            print(f"{number}/{count}: {sum(p.seconds for p in shard):.0f}s")
            for process in shard:
                print(
                    f"  {process.name:18} {process.seconds:5.0f}s {len(process.labels)} files"
                )
        return 0

    processes = shards[index - 1]
    coverage = options.suite == "unit" and not options.no_coverage
    REPORTS.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix=f"{options.suite}-", dir=REPORTS))
    _migrate_once()
    failed = run_shard(processes, options.suite, options.jobs, coverage, workdir)
    below = check_coverage({p.module for p in processes}, workdir) if coverage else []
    return 1 if failed or below else 0


if __name__ == "__main__":
    sys.exit(main())
