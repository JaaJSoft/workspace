"""An event is announced by the service that makes the change, and by it alone.

A view, a task, a receiver or an assistant's tool that announces next to the
service it calls says the fact twice. One that announces in its place leaves
every other caller of that service silent: chat announced an edited message
from its view, so anything else editing one told nobody.

Nothing fails when it happens, the page of whoever clicked still updates. So
this reads the code: outside ``core``, which is the machinery, a call to
``emit``, ``push_event`` or ``notify_sse`` sits in a module's ``services/``.
"""

import ast
from pathlib import Path

from django.test import SimpleTestCase

WORKSPACE = Path(__file__).resolve().parents[2]

ANNOUNCING = {"emit", "push_event", "notify_sse"}

# The machinery itself, and the code no application path runs.
NOT_APPLICATION = {"core", "tests", "migrations"}


def announcements_in(source):
    """Line of each call that announces, in *source*."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
        in ANNOUNCING
    )


def announcements_outside_services():
    found = []
    for path in sorted(WORKSPACE.rglob("*.py")):
        parts = path.relative_to(WORKSPACE).parts
        if NOT_APPLICATION & set(parts) or "services" in parts:
            continue
        found += [
            f"{'/'.join(parts)}:{line}"
            for line in announcements_in(path.read_text(encoding="utf-8"))
        ]
    return found


class OnlyServicesAnnounceTests(SimpleTestCase):
    def test_nothing_announces_outside_a_service(self):
        self.assertEqual(
            announcements_outside_services(),
            [],
            "Hand the write to a service of the module, with who is doing it "
            "(actor=), and let the service announce it.",
        )

    def test_an_announcement_is_found_however_it_is_called(self):
        """The check itself: a bare call, one through its module, one spread
        over several lines, and nothing in a word that merely holds the name."""
        source = (
            "emit(Created, row)\n"
            "events.emit(\n"
            "    Deleted,\n"
            "    row,\n"
            ")\n"
            "notify_sse('presence', user.pk)\n"
            "submit(form)\n"
            "# emit(Commented, row)\n"
        )
        self.assertEqual(announcements_in(source), [1, 2, 6])
