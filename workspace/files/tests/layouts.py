"""Marking the tests that hold under one storage layout only.

The suite runs on a disk, where a blob sits at its node's tree path, and
again on object storage (``WORKSPACE_TEST_STORAGE=s3``), where it sits under
an opaque key (``workspace.files.storage_layout``). A test about what reads
back holds on both. One that asserts where the tree layout puts a blob or a
directory, or runs the disk sync that layout allows, says so here.
"""

from unittest import skipIf

from workspace.common.tests.s3 import ON_OBJECT_STORAGE

tree_layout_only = skipIf(
    ON_OBJECT_STORAGE,
    "asserts the tree layout, which object storage does not use",
)
