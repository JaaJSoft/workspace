"""What a listing of the file browser holds, a page at a time.

A listing is ordered on a key that makes the order total: the sort the user
picked, then the folded name, then the primary key. A page starts after the
key of the last row of the one before it. The cursor carries those values,
not an offset, so a node created or trashed above it never shifts what the
next page holds; and it is never a row to look up again, so the row it was
read from may be gone by the time the next page is asked for.
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from functools import reduce
from operator import or_

import orjson
from django.conf import settings
from django.db.models import (
    BigIntegerField,
    Case,
    Count,
    F,
    IntegerField,
    Q,
    Sum,
    Value,
    When,
)
from django.db.models.expressions import OrderBy
from django.db.models.functions import Coalesce, Lower

from ..filters import ListingFilter
from ..models import File, FileFavorite, FileTag, Tag
from ..queries import (
    accessible_file_ids,
    accessible_files_q,
    owned_files_qs,
    restorable_files_qs,
    shared_files_qs,
    user_files_qs,
)

PAGE_SIZE = 200

DEFAULT = "default"
SORTS = ("name", "size", "created", "modified", "favorite", "type")
# Every value ``ordering`` takes: a sort, or a sort the other way.
ORDERINGS = (DEFAULT, *SORTS, *(f"-{name}" for name in SORTS))

SHARED = "shared"
FAVORITES = "favorites"
RECENT = "recent"
TRASH = "trash"
SPECIALS = (SHARED, FAVORITES, RECENT, TRASH)

_KEY = "listing_key_{}"


class InvalidListing(ValueError):
    """A query string the listing cannot read: the page answers 400."""


@dataclass(frozen=True)
class ListingView:
    """Which listing: at most one of the three is set, none for the root."""

    tag: Tag | None = None
    special: str | None = None
    folder: File | None = None


@dataclass(frozen=True)
class ListingQuery:
    """A listing named in the body of a request, for what acts on all of it:
    its view, the toolbar's filters as a query string spells them, and the
    nodes left out of it one by one."""

    view: ListingView = ListingView()
    filters: dict = field(default_factory=dict)
    include_hidden: bool = False
    exclude: tuple = ()


def listable_folder(user, uuid):
    """The live folder *uuid* whose listing *user* can open, or None."""
    return File.objects.filter(
        accessible_files_q(user),
        uuid=uuid,
        node_type=File.NodeType.FOLDER,
        deleted_at__isnull=True,
    ).first()


def view_nodes(user, view):
    """The nodes *view* shows *user*, unordered and unfiltered."""
    if view.tag is not None:
        tagged = FileTag.objects.filter(tag=view.tag).values("file_id")
        return user_files_qs(user).filter(pk__in=tagged)
    if view.special == SHARED:
        return shared_files_qs(user)
    if view.special == TRASH:
        return (
            restorable_files_qs(user)
            .filter(deleted_at__isnull=False)
            .filter(Q(parent__isnull=True) | Q(parent__deleted_at__isnull=True))
        )
    if view.special == FAVORITES:
        starred = FileFavorite.objects.filter(owner=user).values("file_id")
        return File.objects.filter(
            pk__in=accessible_file_ids(user, include_deleted=False)
        ).filter(pk__in=starred)
    if view.special == RECENT:
        # A folder is dated by its entries, so each upload would bring it up
        # here next to the file just added.
        files = (
            owned_files_qs(user)
            .filter(deleted_at__isnull=True)
            .exclude(node_type=File.NodeType.FOLDER)
        )
        latest = files.order_by("-updated_at", "-pk").values("pk")
        return File.objects.filter(pk__in=latest[: settings.RECENT_FILES_LIMIT])
    if view.folder is not None and view.folder.group_id:
        return File.objects.filter(
            group=view.folder.group, deleted_at__isnull=True, parent=view.folder
        )
    if view.folder is not None:
        return user_files_qs(user).filter(parent=view.folder)
    return user_files_qs(user).filter(parent__isnull=True)


def _folders_first():
    return Case(
        When(node_type=File.NodeType.FOLDER, then=Value(0)),
        default=Value(1),
        output_field=IntegerField(),
    )


@dataclass(frozen=True)
class _Key:
    expression: object
    kind: str  # "int", "str", "datetime" or "uuid"
    descending: bool = False


class Listing:
    """One listing as a request reads it: its view, its filters, its sort.

    *query* names the filters and the ``ordering`` (``name``, ``-size``,
    ``default``...): the request's query string unless another is given.
    *default_ordering* applies without one: the user's Default sort
    preference, which falls back to the view's own order where it does not
    apply. Raises ``InvalidListing`` on a filter or an ordering the listing
    cannot read.
    """

    def __init__(
        self,
        request,
        view,
        *,
        query=None,
        default_ordering=DEFAULT,
        show_hidden=False,
    ):
        self.user = request.user
        self.view = view
        self.show_hidden = show_hidden
        if query is None:
            query = request.GET
        ordering = query.get("ordering")
        if ordering:
            self.field, self.descending = self._parse_ordering(ordering)
        else:
            try:
                self.field, self.descending = self._parse_ordering(default_ordering)
            except InvalidListing:
                self.field, self.descending = DEFAULT, False
        self._filter = ListingFilter(query, queryset=self.base(), request=request)
        if not self._filter.is_valid():
            raise InvalidListing(next(iter(self._filter.errors)))
        self._keys = self._build_keys()

    # --- What it holds ------------------------------------------------------

    @property
    def in_trash(self):
        return self.view.special == TRASH

    @property
    def ordering(self):
        """The ``ordering`` value that names this listing's order."""
        if self.field == DEFAULT:
            return DEFAULT
        return f"-{self.field}" if self.descending else self.field

    @property
    def filters(self):
        """The toolbar's filters as the listing applies them, validated:
        ``q``, ``node_type`` and ``with_tag`` lists, ``favorite`` a
        three-state boolean."""
        return self._filter.form.cleaned_data

    @property
    def is_filtered(self):
        return any(value not in (None, "", []) for value in self.filters.values())

    def base(self):
        """Every node of the listing, before the toolbar's filters."""
        nodes = view_nodes(self.user, self.view)
        if not self.show_hidden:
            nodes = nodes.exclude(name__startswith=".")
        return nodes

    def matching(self):
        """The filtered nodes, in no order."""
        return self._filter.qs

    def nodes(self):
        """The filtered nodes, in listing order, each carrying its key."""
        keyed = self.matching().annotate(
            **{_KEY.format(i): key.expression for i, key in enumerate(self._keys)}
        )
        return keyed.order_by(*self._order_by())

    # --- Pages --------------------------------------------------------------

    def after(self, cursor):
        """The nodes that come after *cursor*, as a condition on ``nodes()``."""
        return self._beyond(self._values(cursor))

    def up_to(self, cursor):
        """The nodes up to *cursor*, its own included."""
        return ~self._beyond(self._values(cursor))

    def cursor_of(self, node):
        """The cursor that ends a page on *node*, a row of ``nodes()``."""
        values = [
            _dump(getattr(node, _KEY.format(i)), key.kind)
            for i, key in enumerate(self._keys)
        ]
        raw = json.dumps([self.ordering, *values], separators=(",", ":"))
        return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()

    def predecessor(self, node):
        """The uuid of the node listed right before *node*, None for the first."""
        values = [getattr(node, _KEY.format(i)) for i in range(len(self._keys))]
        before = self.nodes().filter(self._beyond(values, backwards=True))
        return (
            before.order_by(*self._order_by(reverse=True))
            .values_list("pk", flat=True)
            .first()
        )

    # --- What the footer and the toolbar show -------------------------------

    def totals(self):
        """How many folders, files and shortcuts, and the files' size."""
        return self.base().aggregate(
            folder_count=Count("pk", filter=Q(node_type=File.NodeType.FOLDER)),
            file_count=Count("pk", filter=Q(node_type=File.NodeType.FILE)),
            shortcut_count=Count("pk", filter=Q(node_type=File.NodeType.SHORTCUT)),
            total_size=Coalesce(Sum("size", filter=Q(node_type=File.NodeType.FILE)), 0),
        )

    def filtered_count(self):
        return self.matching().count()

    def tags(self):
        """The user's tags on a node of the listing, the filtered-out ones
        included: what the toolbar offers to filter on."""
        held = FileTag.objects.filter(file__in=self.base().values("pk")).values(
            "tag_id"
        )
        return list(
            Tag.objects.filter(owner=self.user, pk__in=held).order_by(Lower("name"))
        )

    # --- The key ------------------------------------------------------------

    def _parse_ordering(self, value):
        field = value.removeprefix("-")
        if value == DEFAULT:
            return DEFAULT, False
        # A trashed node cannot be starred.
        if field not in SORTS or (field == "favorite" and self.in_trash):
            raise InvalidListing("ordering")
        return field, value.startswith("-")

    def _build_keys(self):
        tail = [_Key(F("sort_name"), "str"), _Key(F("pk"), "uuid")]
        if self.field == DEFAULT:
            if self.view.special == TRASH:
                lead = [_Key(F("deleted_at"), "datetime", descending=True)]
            elif self.view.special == RECENT:
                lead = [_Key(F("updated_at"), "datetime", descending=True)]
            elif self.view.special == SHARED:
                lead = []
            else:
                lead = [_Key(_folders_first(), "int")]
            return [*lead, *tail]
        lead = {
            "name": [],
            "size": [_Key(self._size(), "int")],
            "created": [_Key(F("created_at"), "datetime")],
            "modified": [
                _Key(F("deleted_at" if self.in_trash else "updated_at"), "datetime")
            ],
            "favorite": [_Key(self._starred(), "int")],
            "type": [_Key(_folders_first(), "int")],
        }[self.field]
        return [
            _Key(key.expression, key.kind, self.descending) for key in (*lead, *tail)
        ]

    @staticmethod
    def _size():
        return Case(
            When(node_type=File.NodeType.FILE, then=Coalesce("size", Value(0))),
            default=Value(0),
            output_field=BigIntegerField(),
        )

    def _starred(self):
        starred = FileFavorite.objects.filter(owner=self.user).values("file_id")
        return Case(
            When(pk__in=starred, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        )

    def _order_by(self, reverse=False):
        return [
            OrderBy(F(_KEY.format(i)), descending=key.descending != reverse)
            for i, key in enumerate(self._keys)
        ]

    def _beyond(self, values, backwards=False):
        """The rows after the key *values*, or before them *backwards*."""
        branches = []
        equal = Q()
        for i, (key, value) in enumerate(zip(self._keys, values, strict=True)):
            name = _KEY.format(i)
            lookup = "lt" if key.descending != backwards else "gt"
            branches.append(equal & Q(**{f"{name}__{lookup}": value}))
            equal &= Q(**{name: value})
        return reduce(or_, branches)

    def _values(self, cursor):
        try:
            padded = cursor + "=" * (-len(cursor) % 4)
            payload = orjson.loads(base64.urlsafe_b64decode(padded.encode()))
        except (ValueError, binascii.Error) as exc:
            raise InvalidListing("cursor") from exc
        if (
            not isinstance(payload, list)
            or len(payload) != len(self._keys) + 1
            or payload[0] != self.ordering
        ):
            raise InvalidListing("cursor")
        return [
            _load(value, key.kind)
            for key, value in zip(self._keys, payload[1:], strict=True)
        ]


def queried_nodes(request, query, *, ordered=False):
    """The nodes *query* names, a ``ListingQuery``: what its listing holds
    for the caller now, without the ones it leaves out. In listing order
    when *ordered*. Raises ``InvalidListing`` as ``Listing`` does.
    """
    listing = Listing(
        request, query.view, query=query.filters, show_hidden=query.include_hidden
    )
    nodes = listing.nodes() if ordered else listing.matching()
    return nodes.exclude(pk__in=query.exclude) if query.exclude else nodes


def _dump(value, kind):
    if kind == "datetime":
        return value.isoformat()
    if kind == "uuid":
        return str(value)
    return value


def _load(value, kind):
    if kind == "int" and isinstance(value, int) and not isinstance(value, bool):
        return value
    if kind == "str" and isinstance(value, str):
        return value
    if isinstance(value, str):
        try:
            if kind == "uuid":
                return uuid.UUID(value)
            if kind == "datetime":
                moment = datetime.fromisoformat(value)
                if moment.tzinfo is not None:
                    return moment
        except ValueError as exc:
            raise InvalidListing("cursor") from exc
    raise InvalidListing("cursor")
