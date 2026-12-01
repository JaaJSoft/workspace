"""Change tracking behind CardDAV sync tokens and ETags.

Every write to a person or a list bumps the revision of its address book and
stamps the card with it in ``AddressBookChange``. A sync token is a past
revision: what changed since is every row stamped after it. A card's ETag is
derived from its own stamp, so it moves exactly when the card does.

The hooks are model signals, as for calendars: contacts are written from the
web UI, the REST API, vCard imports, account promotion and CardDAV itself,
and a writer that forgot to call in would leave phones showing stale cards.
The flip side: a queryset ``update()`` sends no signal, so it must not touch
a field a card renders.

A list card names its members, so it changes with its membership and with a
member's UID; both are tracked here too.

A write that changes many cards at once (a vCard import) runs inside
``batched_changes``: the receivers collect the cards, and each address book
is bumped once at the end of the block.
"""

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction
from django.db.models import F, QuerySet
from django.db.models.signals import (
    m2m_changed,
    post_delete,
    post_init,
    post_save,
    pre_delete,
)
from django.dispatch import receiver

from ..models import AddressBook, AddressBookChange, Person, PersonList

# Part of every ETag: bump it when the rendering of a card changes, so
# clients refetch cards whose rows did not move.
RENDER_VERSION = 1


def object_name(card):
    """The CardDAV resource name of a person or a list."""
    return card.dav_name or f"{card.uuid}.vcf"


def object_etag(object_uuid, revision):
    return f'"{object_uuid.hex[:12]}-{revision}-{RENDER_VERSION}"'


def _book_filter(owner_id, group_id):
    return {"owner_id": owner_id} if owner_id is not None else {"group_id": group_id}


def book_revision(owner_id, group_id):
    """The address book's current revision; 0 until anything in it changed."""
    revision = (
        AddressBook.objects.filter(**_book_filter(owner_id, group_id))
        .values_list("sync_revision", flat=True)
        .first()
    )
    return revision or 0


def object_revisions(owner_id, group_id, object_uuids=None):
    """``{object_uuid: revision}`` for the cards of a book that have one.

    A card with no row has not changed since change tracking began, and is
    at revision 0.
    """
    rows = AddressBookChange.objects.filter(
        **{f"address_book__{k}": v for k, v in _book_filter(owner_id, group_id).items()}
    )
    if object_uuids is not None:
        rows = rows.filter(object_uuid__in=object_uuids)
    return dict(rows.values_list("object_uuid", "revision"))


def changes_since(owner_id, group_id, revision):
    """The change rows stamped after *revision*, oldest first."""
    return AddressBookChange.objects.filter(
        **{
            f"address_book__{k}": v for k, v in _book_filter(owner_id, group_id).items()
        },
        revision__gt=revision,
    ).order_by("revision")


def _stamp(owner_id, group_id, names):
    """Bump the book's revision once and stamp every card of *names* with it.

    *names* maps a card's uuid to the name it is reported under.
    """
    book, _created = AddressBook.objects.get_or_create(
        **_book_filter(owner_id, group_id)
    )
    AddressBook.objects.filter(pk=book.pk).update(sync_revision=F("sync_revision") + 1)
    revision = (
        AddressBook.objects.filter(pk=book.pk)
        .values_list("sync_revision", flat=True)
        .get()
    )
    AddressBookChange.objects.bulk_create(
        [
            AddressBookChange(
                address_book=book, object_uuid=uuid, name=name, revision=revision
            )
            for uuid, name in names.items()
        ],
        update_conflicts=True,
        unique_fields=["address_book", "object_uuid"],
        update_fields=["name", "revision"],
    )


class _Batch:
    """The cards a ``batched_changes`` block changed, stamped as it ends."""

    def __init__(self):
        self.names = defaultdict(dict)
        # Persons whose new UID their lists render.
        self.uid_changed = set()

    def add(self, owner_id, group_id, object_uuid, name):
        self.names[(owner_id, group_id)][object_uuid] = name

    def merge(self, other):
        for book, names in other.names.items():
            self.names[book].update(names)
        self.uid_changed |= other.uid_changed

    def flush(self):
        if self.uid_changed:
            # Read now: a membership changed since was stamped on its own.
            for person_list in PersonList.objects.filter(members__in=self.uid_changed):
                self.add(*_card_key(person_list))
        for (owner_id, group_id), names in self.names.items():
            _stamp(owner_id, group_id, names)


_batch = ContextVar("people_sync_batch", default=None)


@contextmanager
def batched_changes():
    """Run the block in one transaction; stamp what it changed as it ends.

    Each address book is bumped once, and every card changed in it shares the
    new revision: a client syncing from any earlier token still sees each of
    them. A block nested in another one is stamped with the outer one, and
    only if its savepoint holds: a nested block rolled back stamps nothing.
    """
    outer = _batch.get()
    batch = _Batch()
    with transaction.atomic():
        token = _batch.set(batch)
        try:
            yield
        finally:
            _batch.reset(token)
        if outer is None:
            batch.flush()
    if outer is not None:
        outer.merge(batch)


def record_change(owner_id, group_id, object_uuid, name):
    """Stamp one card of the address book with a fresh revision."""
    batch = _batch.get()
    if batch is not None:
        batch.add(owner_id, group_id, object_uuid, name)
    else:
        _stamp(owner_id, group_id, {object_uuid: name})


def _card_key(card):
    return card.owner_id, card.group_id, card.uuid, object_name(card)


def _record(card):
    record_change(*_card_key(card))


def _record_cards(cards):
    """Stamp several cards, with one revision per address book."""
    outer = _batch.get()
    batch = outer if outer is not None else _Batch()
    for card in cards:
        batch.add(*_card_key(card))
    if outer is None:
        batch.flush()


def _record_lists(list_ids):
    _record_cards(PersonList.objects.filter(pk__in=list_ids))


def _record_lists_of(person):
    batch = _batch.get()
    if batch is not None:
        batch.uid_changed.add(person.pk)
    else:
        _record_cards(person.lists.all())


def _deleted_on_its_own(origin, model):
    """True when the deletion started from *model* rows, not from their scope.

    Deleting a user or a group cascades to its contacts and to its
    ``AddressBook`` row; stamping a book that is about to disappear would
    recreate it, and fail on the foreign key at commit.
    """
    if isinstance(origin, model):
        return True
    return isinstance(origin, QuerySet) and origin.model is model


# Read from __dict__: a deferred field must not cost a query here.
def _loaded(instance, name):
    return instance.__dict__.get(name)


@receiver(post_init, sender=Person)
def _remember_person(sender, instance, **kwargs):
    instance._sync_scope = (
        _loaded(instance, "owner_id"),
        _loaded(instance, "group_id"),
    )
    instance._sync_uid = _loaded(instance, "import_uid")


@receiver(post_save, sender=Person)
def _on_person_saved(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    previous_scope = getattr(instance, "_sync_scope", (None, None))
    scope = (instance.owner_id, instance.group_id)
    if not created and any(previous_scope) and previous_scope != scope:
        # Moved: the old book must report the card as gone.
        record_change(*previous_scope, instance.uuid, object_name(instance))
    _record(instance)
    previous_uid = getattr(instance, "_sync_uid", None)
    if not created and previous_uid is not None and previous_uid != instance.import_uid:
        _record_lists_of(instance)
    instance._sync_scope = scope
    instance._sync_uid = instance.import_uid


@receiver(pre_delete, sender=Person)
def _collect_person_lists(sender, instance, origin=None, **kwargs):
    if _deleted_on_its_own(origin, Person):
        # Read now: the membership rows go before the person does.
        instance._sync_list_ids = list(instance.lists.values_list("pk", flat=True))


@receiver(post_delete, sender=Person)
def _on_person_deleted(sender, instance, origin=None, **kwargs):
    if not _deleted_on_its_own(origin, Person):
        return
    _record(instance)
    _record_lists(getattr(instance, "_sync_list_ids", []))


@receiver(post_save, sender=PersonList)
def _on_list_saved(sender, instance, raw=False, **kwargs):
    if not raw:
        _record(instance)


@receiver(post_delete, sender=PersonList)
def _on_list_deleted(sender, instance, origin=None, **kwargs):
    if _deleted_on_its_own(origin, PersonList):
        _record(instance)


@receiver(m2m_changed, sender=PersonList.members.through)
def _on_membership_changed(sender, instance, action, reverse, pk_set, **kwargs):
    if action == "pre_clear" and reverse:
        # A person's lists, cleared: which ones is unknowable afterwards.
        instance._sync_cleared_list_ids = list(
            instance.lists.values_list("pk", flat=True)
        )
        return
    if action not in ("post_add", "post_remove", "post_clear"):
        return
    if action != "post_clear" and not pk_set:
        # Adding members already there, or removing absent ones: no change.
        return
    if not reverse:
        _record(instance)
    elif action == "post_clear":
        _record_lists(getattr(instance, "_sync_cleared_list_ids", []))
    else:
        _record_lists(pk_set or [])
