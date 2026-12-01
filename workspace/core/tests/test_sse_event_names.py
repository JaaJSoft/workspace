"""A page may only listen to an event a stream provider declares.

The stream sends ``<slug>.<name>`` and a page binds to it by that name. The
two are plain strings in two languages: a listener on a name nothing sends
raises no error, the page just never hears of it. The imports page listened
to ``imports.job`` while the stream sent ``imports.imports.job``, and a slow
poll hid it.

The check runs one way. An event nobody listens to is fine: a provider does
not know its readers.
"""

import re
from pathlib import Path

from django.test import SimpleTestCase

from workspace.core.sse_registry import sse_registry

WORKSPACE = Path(__file__).resolve().parents[2]
SSE_JS = WORKSPACE / "core" / "static" / "core" / "js" / "sse.js"

# Dispatched by sse.js itself, not by a provider.
CLIENT_EVENTS = {"sse:reconnect"}
# The dot-free names sse.js gives the events of two providers, for Alpine's
# @event.window: prefix -> slug.
ALIASES = {"chat-": "chat", "ai-stream-": "ai_stream"}

_PREFIXES = "|".join(["sse:", *ALIASES])
LISTENED = re.compile(
    rf"""(?:EventListener\(\s*['"]|@)((?:{_PREFIXES})[\w.:-]+?)(?:['"]|\.window)"""
)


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
    return {
        slug: info.provider_cls.events for slug, info in sse_registry.get_all().items()
    }


def _sent_by_a_page(name, sources):
    """Whether the front end dispatches *name* itself: a window event that
    only shares the prefix of an alias."""
    sent = re.compile(
        rf"""(?:\$dispatch\(|CustomEvent\(|_event=)\s*['"]{re.escape(name)}['"]"""
    )
    return any(sent.search(text) for text in sources.values())


def _undeclared(name, declared, sources):
    if name in CLIENT_EVENTS:
        return False
    if name.startswith("sse:"):
        slug, _, event = name.removeprefix("sse:").partition(".")
        return event not in declared.get(slug, ())
    for prefix, slug in ALIASES.items():
        if name.startswith(prefix):
            event = name.removeprefix(prefix)
            return event not in declared[slug] and not _sent_by_a_page(name, sources)
    return True


class SseEventNamesTests(SimpleTestCase):
    def test_every_provider_declares_what_it_sends(self):
        silent = [slug for slug, events in _declared().items() if not events]
        self.assertEqual(silent, [], "Set `events` on the provider class")

    def test_pages_only_listen_to_declared_events(self):
        declared = _declared()
        sources = {
            path: path.read_text(encoding="utf-8") for path in _authored_sources()
        }
        offenders = sorted(
            f"{path.relative_to(WORKSPACE).as_posix()}: {name}"
            for path, text in sources.items()
            for name in set(LISTENED.findall(text))
            if _undeclared(name, declared, sources)
        )

        self.assertEqual(
            offenders,
            [],
            "No stream provider declares these events: the page would never "
            "hear them. Fix the name, or add it to the provider's `events`.",
        )

    def test_the_listener_pattern_reads_both_ways_of_binding(self):
        source = """
            window.addEventListener('sse:files.operation', fn);
            window.removeEventListener("sse:imports.job", fn);
            <div @chat-message_edited.window="x" @sse:reconnect.window="y">
        """
        self.assertEqual(
            LISTENED.findall(source),
            [
                "sse:files.operation",
                "sse:imports.job",
                "chat-message_edited",
                "sse:reconnect",
            ],
        )

    def test_the_aliases_are_still_the_ones_sse_js_dispatches(self):
        source = SSE_JS.read_text(encoding="utf-8")
        for prefix, slug in ALIASES.items():
            with self.subTest(prefix=prefix):
                self.assertIn(f"startsWith('{slug}.')) emit('{prefix}'", source)
