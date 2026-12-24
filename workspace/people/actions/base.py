from abc import abstractmethod
from enum import StrEnum

from workspace.common.actions import BaseAction

from ..entry_types import ENTRY_TYPE_LABELS


class ActionCategory(StrEnum):
    """In the order the menu shows them."""

    CONTACT = "contact"
    EDIT = "edit"
    ORGANIZE = "organize"
    DANGER = "danger"


class BasePersonAction(BaseAction):
    """An action on a contact.

    Every reachable person is editable (no roles), so most actions are
    always offered and only the ones tied to state override ``is_available``.
    """

    category: ActionCategory
    # Position within the category, across the modules that register one.
    order: int = 0
    # What a narrow button shows, where ``label`` would be cut.
    short_label: str = ""

    def resolve_state(self, user):
        """What ``is_available`` needs to know about *user*, read once per
        request and handed to every action as keywords."""
        return {}

    def is_available(self, user, obj, **state):
        return True

    def targets(self, person):
        """The links the action opens, one per detail it can use. Empty for
        an action the page performs itself."""
        return []

    def serialize(self, obj):
        return {
            **super().serialize(obj),
            "short_label": str(self.short_label or self.get_label(obj)),
            "targets": self.targets(obj),
        }


def target(url, label, *, hint="", kind="", entry=None):
    """One link of an action. *kind* and *entry* name the contact detail it
    was made from, for a page to put the link next to it."""
    return {
        "url": url,
        "label": label,
        "hint": str(hint),
        "kind": kind,
        "entry": entry,
    }


class ContactAction(BasePersonAction):
    """Reaching the contact: a link, offered when there is one to follow."""

    category = ActionCategory.CONTACT

    def is_available(self, user, obj, **state):
        return bool(self.targets(obj))


class EntryAction(ContactAction):
    """A contact action with one link per email, phone or address."""

    # The person's field holding the entries, and the keys that tell two apart.
    kind: str
    entry_keys: tuple = ("value",)

    @abstractmethod
    def entry_url(self, entry):
        """The link *entry* makes, or ``""`` when it cannot make one."""

    def entry_label(self, entry):
        return entry["value"]

    def targets(self, person):
        links = []
        for stored in getattr(person, self.kind) or []:
            entry = {key: stored.get(key) or "" for key in self.entry_keys}
            url = self.entry_url({**entry, "type": stored.get("type", "")})
            if url:
                links.append(
                    target(
                        url,
                        self.entry_label(entry),
                        hint=ENTRY_TYPE_LABELS.get(stored.get("type"), ""),
                        kind=self.kind,
                        entry=entry,
                    )
                )
        return links
