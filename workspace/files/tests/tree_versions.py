"""Assertions on the versions a cache is keyed on (``files.services.tree_versions``).

They read a version the way a cached reader does, through ``common.cache.cached``:
a value stored under it is read back until the version moves.
"""

from contextlib import contextmanager
from uuid import uuid4

from workspace.common.cache import cached


def _probe(tag):
    """A reader cached under *tag*; calling what it returns says whether
    *tag* moved since."""
    reads = []

    @cached(key=f"probe:{uuid4()}", ttl=None, tags=[tag])
    def read():
        reads.append(None)
        return len(reads)

    first = read()
    return lambda: read() != first


class TreeVersionAssertions:
    @contextmanager
    def assertMoves(self, *tags):
        """The block moves every one of *tags*."""
        moved = {tag: _probe(tag) for tag in tags}
        yield
        for tag, probe in moved.items():
            self.assertTrue(probe(), f"{tag} did not move")

    @contextmanager
    def assertStill(self, *tags):
        """The block moves none of *tags*."""
        moved = {tag: _probe(tag) for tag in tags}
        yield
        for tag, probe in moved.items():
            self.assertFalse(probe(), f"{tag} moved")
