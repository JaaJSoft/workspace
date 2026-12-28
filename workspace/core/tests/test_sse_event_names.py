"""The mechanical half of the stream events standard.

An event has a type, ``<module>.<resource>.<verb>``, declared by a class of
its module's ``events.py``, and a page binds to it as ``sse:<type>``. The two
are plain strings
in two languages: a listener on a type nothing sends raises no error, the page
just never hears of it. The imports page listened to ``imports.job`` while the
stream sent ``imports.imports.job``, and a slow poll hid it.

The listener check runs one way. An event nobody listens to is fine: whoever
emits one does not know its readers.

A resource is announced from its first event to its last, so a type that says
something began comes with the one that says it ended. Files announced a file
back from the trash and never its going there, and a reader of the stream kept
files that were gone.
"""

import importlib
import inspect
import re
from pathlib import Path

from django.apps import apps
from django.test import SimpleTestCase

from workspace.core.events import Event, event_registry
from workspace.core.sse_registry import sse_registry

WORKSPACE = Path(__file__).resolve().parents[2]

# Dispatched by sse.js itself, not by a provider.
CLIENT_EVENTS = {"reconnect"}

# No dash: Alpine's .dot modifier turns every dash of a binding into a dot.
TYPE = re.compile(r"[a-z][a-z_]*\.[a-z][a-z_]*\.[a-z][a-z_]*")

# The verbs that go together: a resource with a type of one has a type of
# one of the others. A lock acquired is released, what is created is deleted,
# what started finished, ended, completed or failed.
COUNTERPARTS = {
    "created": {"deleted"},
    "deleted": {"created"},
    "trashed": {"restored"},
    "restored": {"trashed"},
    "acquired": {"released"},
    "released": {"acquired"},
    "added": {"removed"},
    "removed": {"added"},
    "pinned": {"unpinned"},
    "unpinned": {"pinned"},
    "joined": {"left"},
    "left": {"joined", "added"},
    "started": {"finished", "ended", "completed", "failed"},
    "finished": {"started"},
    "ended": {"started"},
    "completed": {"started"},
    "failed": {"started"},
}

# 'sse:files.lock.released' in a script, whatever it is handed to.
QUOTED = re.compile(r"""['"]sse:([\w.-]+)['"]""")
# @sse:chat-message-created.dot.window in a template.
BOUND = re.compile(r"""(?:@|x-on:)sse:([\w-]+)((?:\.[\w-]+)*)=""")


def _authored_sources():
    for suffix in ("*.html", "*.js"):
        for path in WORKSPACE.rglob(suffix):
            parts = set(path.relative_to(WORKSPACE).parts)
            if not parts & {"templates", "static"}:
                continue
            if parts & {"vendor", "tests", "node_modules"}:
                continue
            yield path


def _declared():
    return {event_cls.type for event_cls in event_registry.all()}


def _written():
    """Every event class a module's ``events.py`` defines."""
    for config in apps.get_app_configs():
        if not config.name.startswith("workspace."):
            continue
        if not (Path(config.path) / "events.py").exists():
            continue
        module = importlib.import_module(f"{config.name}.events")
        for value in vars(module).values():
            if (
                inspect.isclass(value)
                and issubclass(value, Event)
                and value.__module__ == module.__name__
                and "type" in vars(value)
            ):
                yield value


def announced_by_halves(types, ending_by_themselves=()):
    """The types of *types* whose counterpart is missing, each with the verbs
    one of which its resource should also have.

    A type of *ending_by_themselves* needs none: it stops being true after
    its ``lifetime`` (someone typing), and nobody says when.
    """
    verbs = {}
    for event_type in types:
        resource, _dot, verb = event_type.rpartition(".")
        verbs.setdefault(resource, set()).add(verb)
    halves = {}
    for event_type in types:
        resource, _dot, verb = event_type.rpartition(".")
        wanted = COUNTERPARTS.get(verb)
        if wanted is None or event_type in ending_by_themselves:
            continue
        if not wanted & verbs[resource]:
            halves[event_type] = sorted(wanted)
    return halves


def listened(text):
    """The events *text* listens to, as sse.js names them without ``sse:``.

    A binding written with dashes and no ``.dot`` comes back as written: it
    names an event the stream never dispatches.
    """
    names = set(QUOTED.findall(text))
    for name, modifiers in BOUND.findall(text):
        dotted = "dot" in modifiers.split(".")
        names.add(name.replace("-", ".") if dotted else name)
    return names


class SseEventNamesTests(SimpleTestCase):
    def test_every_written_event_is_registered(self):
        forgotten = sorted(
            f"{event_cls.__module__}.{event_cls.__name__}"
            for event_cls in _written()
            if event_registry.get(event_cls.type) is not event_cls
        )
        self.assertEqual(
            forgotten,
            [],
            "Call event_registry.register_module(events) from the module's "
            "AppConfig.ready()",
        )

    def test_every_event_rides_a_registered_stream(self):
        streams = set(sse_registry.get_all())
        adrift = sorted(
            f"{event_cls.type} -> {event_cls.stream_slug()}"
            for event_cls in event_registry.all()
            if event_cls.stream_slug() not in streams
        )
        self.assertEqual(
            adrift, [], "No stream provider carries these: nothing would send them"
        )

    def test_every_stream_carries_an_event(self):
        silent = sorted(
            slug for slug in sse_registry.get_all() if not event_registry.types_of(slug)
        )
        self.assertEqual(silent, [])

    def test_an_event_is_declared_in_its_own_module(self):
        misplaced = sorted(
            event_cls.type
            for event_cls in _written()
            if event_cls.__module__ != f"workspace.{event_cls.module()}.events"
        )
        self.assertEqual(misplaced, [])

    def test_what_an_event_supersedes_by_is_one_of_its_fields(self):
        unknown = sorted(
            event_cls.type
            for event_cls in event_registry.all()
            if event_cls.supersedes
            and event_cls.supersedes not in event_cls().get_fields()
        )
        self.assertEqual(unknown, [])

    def test_a_type_is_module_resource_verb(self):
        modules = {
            config.label
            for config in apps.get_app_configs()
            if config.name.startswith("workspace.")
        }
        malformed = sorted(
            event_type
            for event_type in _declared()
            if not TYPE.fullmatch(event_type) or event_type.split(".")[0] not in modules
        )
        self.assertEqual(
            malformed,
            [],
            "A type is <module>.<resource>.<verb>: lowercase words, an "
            "underscore inside a word, never a dash",
        )

    def test_what_begins_is_announced_when_it_ends(self):
        halves = announced_by_halves(
            _declared(),
            ending_by_themselves={
                event_cls.type
                for event_cls in event_registry.all()
                if event_cls.lifetime is not None
            },
        )
        self.assertEqual(
            halves,
            {},
            "A resource is announced from its first event to its last: declare "
            "the missing type, and emit it from every code path that makes the "
            "change. A new verb that opens or closes something joins "
            "COUNTERPARTS with the verb it goes with.",
        )

    def test_a_type_announced_by_halves_is_found(self):
        types = {
            "files.file.trashed",
            "files.lock.acquired",
            "files.lock.released",
            "ai.task.started",
            "ai.task.failed",
            "chat.member.added",
            "chat.member.removed",
            "chat.member.left",
            "chat.typing.started",
            "chat.message.updated",
        }
        self.assertEqual(
            announced_by_halves(types, ending_by_themselves={"chat.typing.started"}),
            {"files.file.trashed": ["restored"]},
        )
        self.assertEqual(
            announced_by_halves({"chat.typing.started", "ai.task.completed"}),
            {
                "chat.typing.started": ["completed", "ended", "failed", "finished"],
                "ai.task.completed": ["started"],
            },
        )

    def test_pages_only_listen_to_declared_events(self):
        known = _declared() | CLIENT_EVENTS
        offenders = sorted(
            f"{path.relative_to(WORKSPACE).as_posix()}: sse:{name}"
            for path in _authored_sources()
            for name in listened(path.read_text(encoding="utf-8"))
            if name not in known
        )

        self.assertEqual(
            offenders,
            [],
            "No event class declares these types: the page would never hear "
            "them. Fix the type, declare it in the module's events.py, or add "
            ".dot to a template binding written with dashes.",
        )

    def test_both_ways_of_listening_are_read(self):
        source = """
            window.addEventListener('sse:files.operation.progressed', fn);
            this._on(window, "sse:files.lock.released", fn);
            <div @sse:chat-message-updated.dot.window="x"
                 @sse:reconnect.window="y"
                 @sse:calls-diagnostic_signal-sent.window="never fires">
        """
        self.assertEqual(
            listened(source),
            {
                "files.operation.progressed",
                "files.lock.released",
                "chat.message.updated",
                "reconnect",
                "calls-diagnostic_signal-sent",
            },
        )
