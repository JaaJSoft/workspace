---
paths:
  - "workspace/*/tests/**/*.py"
  - "workspace/test_runner.py"
---

# Python tests

## Media root

`MEDIA_ROOT` defaults to `BASE_DIR`, so a test that saves file content would write real blobs into the checkout under `files/users/<username>/` - a path `.gitignore` hides, so nothing surfaces it. `TEST_RUNNER` (`workspace/test_runner.py`) redirects the media root to a temporary directory for the whole run and removes it afterwards, so **no test needs its own `MEDIA_ROOT` override to stay out of the tree**. Never re-introduce the `override_settings(MEDIA_ROOT=tempfile.mkdtemp())` idiom for that purpose; write content and read `settings.MEDIA_ROOT` when a path is needed.

Under `--parallel` each worker gets its own `worker-<pid>/` subdirectory of that root: Django clones the database per worker but never the media tree, and storage paths are built from fixture names that repeat across test classes (`files/users/alice/`, `files/groups/Team/`), so a shared root lets one worker overwrite a blob another is asserting on.

The one case that still warrants an isolated root is a test that **walks** the media tree - a sync reconciliation asserting how many nodes it created, a purge command deleting every blob no row points at. A rolled-back transaction takes the rows away but leaves the files, so those tests would see earlier tests' leftovers. Use `IsolatedMediaRootMixin` from `workspace/common/tests/media.py` (mixed in before the `TestCase` base, `super().setUp()` first); it exposes the fresh directory as `self.media_root`.

## Object storage

The `files` suite also runs with every blob on a real S3-compatible server (`s3-live` in CI; locally `WORKSPACE_TEST_STORAGE=s3` plus the `WORKSPACE_S3_*` connection variables of `workspace/common/tests/s3.py`). The runner gives the run a bucket of its own, and `IsolatedMediaRootMixin` gives a test an empty prefix of it, so a test written against the storage API holds on both backends. Read and write blobs through `default_storage` (`is_file`, `is_dir`, `iter_blobs`, `open`), never `os.path` under `MEDIA_ROOT`. A test that can only hold on a disk - a patched `os` call, a file's permission bits, a path handed to a tool - says so with `@local_storage_only`.

The two backends do not lay the file tree out the same way (see *Stored blobs* in `backend/stored-files.md`): a disk mirrors it, a bucket keeps each blob under an opaque key. Find a file's blob through its row (`node.content.name`), never by building its tree path, and run the commit hook of a content write (`captureOnCommitCallbacks(execute=True)`) before asserting that the blob it replaced is gone: a bucket drops it only once the write's transaction commits. A test that asserts where the tree layout puts a blob or a directory, or that runs the disk sync, says so with `@tree_layout_only` (`workspace/files/tests/layouts.py`). The files flows under opaque keys are tested on a moto bucket in every run, on `ObjectStorageTestCase` (`workspace/files/tests/object_storage.py`): what a tree-only test pins down on a disk gets its counterpart there.
