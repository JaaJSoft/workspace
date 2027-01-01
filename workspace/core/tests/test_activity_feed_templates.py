from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.template.loader import render_to_string
from django.test import SimpleTestCase


class _Attributes(HTMLParser):
    """The attributes of every *tag* of a page, entities decoded."""

    def __init__(self, tag):
        super().__init__()
        self.wanted = tag
        self.found = []

    def handle_starttag(self, tag, attrs):
        if tag == self.wanted:
            self.found.append(dict(attrs))


def _attributes(html, tag):
    parser = _Attributes(tag)
    parser.feed(html)
    return parser.found


def _event(actor):
    return {
        "icon": "file",
        "label": "File created",
        "description": "report.pdf",
        "timestamp": datetime(2026, 3, 2, 9, tzinfo=UTC),
        "url": "/files",
        "actor": actor,
    }


class OlderActivityLinkTests(SimpleTestCase):
    def test_the_link_asks_for_the_same_search(self):
        for template in ("activity_feed", "activity_page"):
            for search in ("R&D", "C#", "a+b", "50%", "été"):
                with self.subTest(template=template, search=search):
                    html = render_to_string(
                        f"core/partials/{template}.html",
                        {
                            "activity_events": [_event(None)],
                            "activity_source": "files",
                            "activity_search": search,
                            "activity_has_more": True,
                            "activity_next_offset": 10,
                            "activity_prefix": "feed",
                            "activity_base_url": "/dashboard/activity",
                        },
                    )
                    (link,) = (a for a in _attributes(html, "a") if "x-target" in a)
                    self.assertEqual(
                        parse_qs(urlsplit(link["href"]).query),
                        {"source": ["files"], "q": [search], "offset": ["10"]},
                    )


class ActivityActorNameTests(SimpleTestCase):
    def _display_name(self, full_name):
        html = render_to_string(
            "core/partials/activity_item.html",
            {"event": _event({"id": 7, "username": "amartin", "full_name": full_name})},
        )
        (avatar,) = _attributes(html, "user-avatar")
        return avatar["display-name"]

    def test_the_actor_is_shown_by_full_name(self):
        self.assertEqual(self._display_name("Alice Martin"), "Alice Martin")

    def test_an_actor_without_a_name_is_shown_by_username(self):
        self.assertEqual(self._display_name(""), "amartin")
