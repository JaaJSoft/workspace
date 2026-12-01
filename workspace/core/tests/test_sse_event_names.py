"""The mechanical half of the stream events standard.

An event has a type, ``<module>.<resource>.<verb>``, which its provider
declares, and a page binds to it as ``sse:<type>``. The two are plain strings
in two languages: a listener on a type nothing sends raises no error, the page
just never hears of it. The imports page listened to ``imports.job`` while the
stream sent ``imports.imports.job``, and a slow poll hid it.

The listener check runs one way. An event nobody listens to is fine: a
provider does not know its readers.
"""

import re
from collections import Counter
from pathlib import Path

from django.apps import apps
from django.test import SimpleTestCase

from workspace.core.sse_registry import sse_registry

WORKSPACE = Path(__file__).resolve().parents[2]

# Dispatched by sse.js itself, not by a provider.
CLIENT_EVENTS = {"reconnect"}

# No dash: Alpine's .dot modifier turns every dash of a binding into a dot.
TYPE = re.compile(r"[a-z][a-z_]*\.[a-z][a-z_]*\.[a-z][a-z_]*")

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
    """Every declared type, as many times as providers declare it."""
    return Counter(
        event_type
        for info in sse_registry.get_all().values()
        for event_type in info.provider_cls.events
    )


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
    def test_every_provider_declares_what_it_sends(self):
        silent = [
            slug
            for slug, info in sse_registry.get_all().items()
            if not info.provider_cls.events
        ]
        self.assertEqual(silent, [], "Set `events` on the provider class")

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

    def test_a_type_has_one_provider(self):
        shared = sorted(
            event_type for event_type, count in _declared().items() if count > 1
        )
        self.assertEqual(shared, [])

    def test_pages_only_listen_to_declared_events(self):
        known = set(_declared()) | CLIENT_EVENTS
        offenders = sorted(
            f"{path.relative_to(WORKSPACE).as_posix()}: sse:{name}"
            for path in _authored_sources()
            for name in listened(path.read_text(encoding="utf-8"))
            if name not in known
        )

        self.assertEqual(
            offenders,
            [],
            "No stream provider declares these events: the page would never "
            "hear them. Fix the type, add it to the provider's `events`, or "
            "add .dot to a template binding written with dashes.",
        )

    def test_both_ways_of_listening_are_read(self):
        source = """
            window.addEventListener('sse:files.operation.progressed', fn);
            this._on(window, "sse:files.lock.released", fn);
            <div @sse:chat-message-updated.dot.window="x"
                 @sse:reconnect.window="y"
                 @sse:chat-call_signal-sent.window="never fires">
        """
        self.assertEqual(
            listened(source),
            {
                "files.operation.progressed",
                "files.lock.released",
                "chat.message.updated",
                "reconnect",
                "chat-call_signal-sent",
            },
        )
