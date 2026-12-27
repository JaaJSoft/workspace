"""Bring a vCard file into one address book without duplicating what is there.

A person card is matched on its UID first (the ``import_uid`` a previous
import stored, or our own ``urn:uuid:`` when the file is one of our exports),
then on any of its emails. A match is updated from the card; anything else
is created with ``source="import"``. Group cards become lists, their members
resolved by UID against the cards of the same file and the address book.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from functools import reduce
from itertools import batched
from operator import or_

from django.db.models import Q
from django.db.models.functions import Lower

from workspace.common.text import fold_text

from ..models import SOURCE_IMPORT, Person, PersonList, require_one_scope
from .avatar import save_avatar_from_card
from .lists import add_members, create_list
from .persons import create_person, update_person
from .sync_log import batched_changes
from .vcard import UUID_URN_PREFIX, own_uuid, parse_vcards, uid_key

# SQLite refuses an OR chain of a thousand terms.
_EMAILS_PER_QUERY = 500


@dataclass
class ImportReport:
    created: int = 0
    updated: int = 0
    lists: int = 0
    # The rows the person cards became, in card order; not part of the wire report.
    persons: list = field(default_factory=list)

    def as_dict(self):
        return {"created": self.created, "updated": self.updated, "lists": self.lists}


def _email_keys(person):
    """The person's emails as a card's email is compared with them."""
    return {e.get("value", "").lower() for e in person.emails or []} - {""}


class _Matches:
    """The persons of the address book the file's cards can match.

    Read up front, in book order, and kept current as cards are stored: a
    card can match a person an earlier card of the same file created or
    changed.
    """

    def __init__(self, scope, cards):
        self.scope = scope
        self._persons = {}
        self._by_import_uid = {}
        self._by_uid_key = {}
        self._by_uuid = {}
        self._by_email = defaultdict(list)
        self._email_keys = {}
        uids = {u for card in cards for u in (card.uid, *card.member_uids) if u}
        self._emails = {
            entry["value"].strip().lower()
            for card in cards
            for entry in card.fields["emails"]
        } - {""}
        if uids:
            own = {own_uuid(uid) for uid in uids} - {None}
            # The UIDs as _by_uid_key compares them, spelled both ways.
            keys = {uid_key(uid) for uid in uids}
            spellings = keys | {f"{UUID_URN_PREFIX}{key}" for key in keys}
            near = self._book().annotate(import_uid_lower=Lower("import_uid"))
            for person in near.filter(
                Q(import_uid__in=uids)
                | Q(import_uid_lower__in=spellings)
                | Q(uuid__in=own)
            ):
                person = self._persons.setdefault(person.uuid, person)
                self._index_uids(person)
        for chunk in batched(sorted(self._emails), _EMAILS_PER_QUERY, strict=False):
            # The search_text prefilter of person_with_email, for every email at once.
            near = reduce(or_, (Q(search_text__contains=fold_text(e)) for e in chunk))
            for person in self._book().filter(near):
                person = self._persons.setdefault(person.uuid, person)
                keys = _email_keys(person) & set(chunk)
                for key in keys:
                    self._by_email[key].append(person)
                self._email_keys.setdefault(person.uuid, set()).update(keys)

    def _book(self):
        return Person.objects.filter(**self.scope)

    def _index_uids(self, person):
        self._by_uuid[person.uuid] = person
        if person.import_uid:
            self._by_import_uid.setdefault(person.import_uid, person)
            self._by_uid_key.setdefault(uid_key(person.import_uid), person)

    def by_uid(self, uid):
        """The person *uid* names: as it is written first, then with or without
        ``urn:uuid:`` and in any case, the way Apple writes a list's members."""
        return (
            self._by_import_uid.get(uid)
            or self._by_uuid.get(own_uuid(uid))
            or self._by_uid_key.get(uid_key(uid))
        )

    def by_email(self, emails):
        for entry in emails:
            persons = self._by_email.get(entry["value"].strip().lower())
            if not persons:
                continue
            if len(persons) == 1:
                return persons[0]
            # A tie goes to the first in the book's order, by the names the
            # earlier cards left, and in the database's own collation.
            first = (
                Person.objects.filter(pk__in=[p.pk for p in persons])
                .values_list("pk", flat=True)
                .first()
            )
            return self._persons[first]
        return None

    def stored(self, person):
        """Index *person* as its card left it."""
        self._persons[person.uuid] = person
        self._index_uids(person)
        keys = _email_keys(person) & self._emails
        held = self._email_keys.get(person.uuid, set())
        for key in held - keys:
            self._by_email[key].remove(person)
        for key in keys - held:
            self._by_email[key].append(person)
        self._email_keys[person.uuid] = keys


def _match(matches, card):
    if card.uid:
        person = matches.by_uid(card.uid)
        if person is not None:
            return person
    return matches.by_email(card.fields["emails"])


def _store_person(matches, card, report):
    person = _match(matches, card)
    fields = dict(card.fields)
    if person is None:
        person = create_person(
            **matches.scope,
            source=SOURCE_IMPORT,
            import_uid=card.uid,
            **fields,
        )
        report.created += 1
    else:
        # A person found by email adopts the card's UID so the next import
        # finds it straight away; our own urn is not an import uid.
        if card.uid and not person.import_uid and own_uuid(card.uid) != person.uuid:
            fields["import_uid"] = card.uid
        update_person(person, **fields)
        report.updated += 1
    if card.photo is not None:
        save_avatar_from_card(person, card.photo)
    matches.stored(person)
    return person


def _store_list(scope, lists, card, members, report):
    name = card.fields["display_name"]
    person_list = lists.get(name)
    if person_list is None:
        person_list = lists[name] = create_list(**scope, name=name)
    add_members(person_list, members)
    report.lists += 1
    return person_list


def import_vcards(text, *, owner=None, group=None):
    """Import every card of ``text`` into the address book. Raises VCardError."""
    require_one_scope(owner, group)
    scope = {"owner": owner, "group": group}
    cards = parse_vcards(text)
    report = ImportReport()
    with batched_changes():
        matches = _Matches(scope, cards)
        by_uid = {}
        for card in cards:
            if card.kind != "group":
                person = _store_person(matches, card, report)
                report.persons.append(person)
                by_uid[str(person.uuid)] = person
                if card.uid:
                    by_uid[uid_key(card.uid)] = person
        groups = [card for card in cards if card.kind == "group"]
        names = {card.fields["display_name"] for card in groups}
        lists = (
            {pl.name: pl for pl in PersonList.objects.filter(**scope, name__in=names)}
            if names
            else {}
        )
        for card in groups:
            members = []
            for uid in card.member_uids:
                member = by_uid.get(uid_key(uid)) or matches.by_uid(uid)
                if member is not None and member not in members:
                    members.append(member)
            _store_list(scope, lists, card, members, report)
    return report
