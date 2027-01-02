"""Reaching a contact through what no other module handles: a phone, a map."""

from urllib.parse import quote, urlencode

import regex
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from . import PersonActionRegistry
from .base import EntryAction

_OPENSTREETMAP_SEARCH = "https://www.openstreetmap.org/search"
# "ext. 12", "x12", ";ext=12", ",12": what is dialed once the call is answered.
# The keys of a phone.
_DIALED = frozenset("0123456789+*#")
_EXTENSION = regex.compile(r"[;,].*|(?:ext|x)[.: ]*[0-9]+$", regex.DOTALL)


def dialable(number):
    """*number* as a ``tel:`` link takes it, or ``""`` for one that holds
    letters and cannot be dialed as it is written."""
    number = _EXTENSION.sub("", number.strip().lower().removeprefix("tel:"))
    if number.startswith("+"):
        # +33 (0)1...: the zero is for calls from inside the country only.
        number = number.replace("(0)", "")
    if any(char.isalpha() for char in number):
        return ""
    dialed = "".join(char for char in number if char in _DIALED)
    return dialed if dialed.strip("+*#") else ""


@PersonActionRegistry.register
class CallAction(EntryAction):
    id = "call"
    # With a context: the bare word is a noun in another catalog ("Appel").
    label = pgettext_lazy("contact action", "Call")
    icon = "phone"
    kind = "phones"
    # The type too: one number can be both a phone and a fax.
    entry_keys = ("value", "type")
    order = 20

    def entry_url(self, entry):
        number = "" if entry["type"] == "fax" else dialable(entry["value"])
        return f"tel:{quote(number, safe='+*')}" if number else ""


@PersonActionRegistry.register
class OpenMapAction(EntryAction):
    id = "open_map"
    label = _("Open on a map")
    short_label = pgettext_lazy("contact action", "Map")
    icon = "map-pin"
    kind = "addresses"
    entry_keys = ("street", "postal_code", "city", "region", "country")
    order = 50

    def entry_label(self, entry):
        town = f"{entry['postal_code']} {entry['city']}"
        lines = (entry["street"], town, entry["region"], entry["country"])
        # A street synced from a phone can span several lines.
        return ", ".join(" ".join(line.split()) for line in lines if line.strip())

    def entry_url(self, entry):
        query = self.entry_label(entry)
        if not query:
            return ""
        return f"{_OPENSTREETMAP_SEARCH}?{urlencode({'query': query})}"
