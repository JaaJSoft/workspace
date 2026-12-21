from types import SimpleNamespace

from django.test import SimpleTestCase

from workspace.common.svg_draw import cap_memory

CAP = 256 * 1024 * 1024
UNLIMITED = -1


def _resource(*, refused, current):
    """A stand-in for the resource module: *refused* makes setrlimit fail,
    *current* is the soft limit getrlimit reports."""
    calls = []

    def setrlimit(which, limits):
        calls.append(limits)
        if refused:
            raise OSError("not permitted in this sandbox")

    return SimpleNamespace(
        RLIMIT_DATA=2,
        RLIM_INFINITY=UNLIMITED,
        setrlimit=setrlimit,
        getrlimit=lambda which: (current, current),
        calls=calls,
    )


class CapMemoryTests(SimpleTestCase):
    def test_the_cap_is_set(self):
        resource = _resource(refused=False, current=UNLIMITED)

        cap_memory(CAP, resource)

        self.assertEqual(resource.calls, [(CAP, CAP)])

    def test_a_process_left_uncapped_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "memory cap could not be set"):
            cap_memory(CAP, _resource(refused=True, current=UNLIMITED))

    def test_a_process_left_with_more_than_the_cap_is_refused(self):
        with self.assertRaises(SystemExit):
            cap_memory(CAP, _resource(refused=True, current=CAP * 4))

    def test_a_tighter_limit_already_in_place_is_kept(self):
        cap_memory(CAP, _resource(refused=True, current=CAP // 2))
