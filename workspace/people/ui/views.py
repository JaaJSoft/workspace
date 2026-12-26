from hashlib import sha256
from itertools import groupby
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import capfirst
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.exceptions import ValidationError

from workspace.common.prefetch import prefetchable
from workspace.common.text import fold_text
from workspace.common.uuids import parse_uuid_or_none
from workspace.people.actions import actions_for
from workspace.people.entry_types import ENTRY_TYPE_LABELS
from workspace.people.message_counts import message_count_registry
from workspace.people.models import (
    ADDRESS_TYPES,
    EMAIL_TYPES,
    PHONE_TYPES,
    initial_of,
)
from workspace.people.queries import (
    reachable_list,
    reachable_person,
    user_person_lists,
    user_persons,
)
from workspace.people.scopes import parse_scope, scope_label
from workspace.people.sections import render_sections
from workspace.people.serializers import PersonSerializer
from workspace.people.services.preferences import (
    MOST_CONTACTED,
    RECENTLY_ADDED,
    SORT_CHOICES,
    SORTS,
    preferred_sort,
)


def _typed(types):
    return [(value, ENTRY_TYPE_LABELS[value]) for value in types]


ENTRY_KINDS = [
    ("emails", _("Emails"), _typed(EMAIL_TYPES)),
    ("phones", _("Phones"), _typed(PHONE_TYPES)),
    ("addresses", _("Addresses"), _typed(ADDRESS_TYPES)),
]


PAGE_SIZE = 100
# Past this SQLite refuses the number, and no address book gets near it.
MAX_ROWS = 10**9

# What person_row.html reads: a column missing here costs a query per row.
ROW_FIELDS = (
    "uuid",
    "display_name",
    "organization",
    "emails",
    "has_avatar",
    "updated_at",
    "group__name",
    "linked_user__username",
)


def _letter(person):
    return initial_of(person.display_name)


def _filtered_persons(request):
    """The matching persons, plus the filters that were actually applied.

    A scope or a list the user cannot reach is dropped rather than refused,
    and the caller echoes back only what survived - otherwise the page would
    reopen with a filter its own listing does not honour.
    """
    qs = (
        user_persons(request.user)
        .select_related("linked_user", "group")
        .only(*ROW_FIELDS)
    )
    query = request.GET.get("q", "").strip()
    if query:
        qs = qs.filter(search_text__contains=fold_text(query))
    scope = request.GET.get("scope", "")
    if scope:
        try:
            qs = qs.filter(**parse_scope(request.user, scope))
        except ValidationError:
            scope = ""
    list_uuid = parse_uuid_or_none(request.GET.get("list", ""))
    person_list = reachable_list(request.user, list_uuid) if list_uuid else None
    if person_list is not None:
        qs = qs.filter(lists=person_list)
    applied = {
        "query": query,
        "scope": scope,
        "list_uuid": str(person_list.uuid) if person_list is not None else "",
    }
    return qs.order_by("sort_key", "display_name", "uuid"), applied


def _grouped(persons, section, shown=""):
    """``[(header, persons)]``: *persons* cut wherever *section* changes.

    The first header is empty when it is *shown*, the one the page above
    ended under."""
    groups = [(header, list(items)) for header, items in groupby(persons, key=section)]
    if groups and groups[0][0] == shown:
        groups[0] = ("", groups[0][1])
    return groups


def _added_section(today):
    """The period a contact was added in, seen from *today*. The periods get
    older as the list goes down, so each one is a single run of rows."""

    def section(person):
        day = timezone.localtime(person.created_at).date()
        age = (today - day).days
        if age <= 0:
            return gettext("Today")
        if age == 1:
            return gettext("Yesterday")
        if age < 7:
            return gettext("Last 7 days")
        if age < 30:
            return gettext("Last 30 days")
        # French writes months lowercase, a header starts with a capital.
        return capfirst(date_format(day, "YEAR_MONTH_FORMAT"))

    return section


def _count_section(count):
    if count >= 100:
        return gettext("100 messages or more")
    if count >= 10:
        return gettext("10 to 99 messages")
    if count >= 1:
        return gettext("1 to 9 messages")
    return gettext("No messages")


def _addresses(emails):
    return {
        entry["value"].strip().lower()
        for entry in emails or []
        if isinstance(entry, dict) and str(entry.get("value", "")).strip()
    }


def _message_counts(user, qs):
    """``{uuid: messages exchanged with any of its addresses}`` for every
    contact of *qs*, in its order."""
    addresses = {
        uuid: _addresses(emails) for uuid, emails in qs.values_list("uuid", "emails")
    }
    per_address = message_count_registry.counts(user, set().union(*addresses.values()))
    return {
        uuid: sum(per_address[a] for a in found) for uuid, found in addresses.items()
    }


def _sort(request):
    """The order the request asks for, else the one the user chose last."""
    asked = request.GET.get("sort", "")
    return asked if asked in SORTS else preferred_sort(request.user)


def _row_count(request, name):
    """The number of rows the parameter gives, 0 for anything unreadable."""
    try:
        count = int(request.GET.get(name, 0))
    except ValueError:
        return 0
    return count if 0 <= count <= MAX_ROWS else 0


def _digest(uuids, counts):
    """Stands for these rows in this order, short enough for an address.

    With *counts*, for the header of each as well: a count can move a contact
    under another one without changing its rank."""
    headers = (_count_section(counts[uuid]) for uuid in uuids) if counts else ()
    return sha256(
        "".join([*(uuid.hex for uuid in uuids), *headers]).encode()
    ).hexdigest()[:16]


def _list_context(request, offset=0, rows=0):
    """One page of the list, and the address of the next one.

    The page starts under the *offset* rows already shown, or at the top with
    *rows* of them when more than a page is asked for. The order can change
    between two pages (a contact added or renamed elsewhere, messages counted
    again), and a page cut from the new one would skip some contacts and put
    others under the wrong header. So the address of a page carries a digest
    of the rows above it: when they are no longer the same, the list is sent
    again from its top, down to the end of the page asked for.
    """
    qs, applied = _filtered_persons(request)
    sort = _sort(request)
    end = offset + PAGE_SIZE if offset else max(rows, PAGE_SIZE)
    counts = {}
    if sort == MOST_CONTACTED:
        # The counts come from other modules, so every contact is ranked here.
        # A stable sort: equal counts stay in the order of the query, by name.
        counts = _message_counts(request.user, qs)
        ranked = sorted(counts, key=lambda uuid: -counts[uuid])

        def section(person):
            return _count_section(person.message_count)

    else:
        if sort == RECENTLY_ADDED:
            qs = qs.order_by("-created_at", "-uuid").only(*ROW_FIELDS, "created_at")
            section = _added_section(timezone.localdate())
        else:
            section = _letter
        # One more than needed: whether it comes back says if a page follows.
        ranked = list(qs.values_list("uuid", flat=True)[: end + 1])
    if offset and request.GET.get("above") != _digest(ranked[:offset], counts):
        offset = 0

    found = qs.in_bulk(ranked[offset:end])
    persons = [found[uuid] for uuid in ranked[offset:end] if uuid in found]
    for person in persons:
        person.message_count = counts.get(person.uuid, 0)
    next_url = ""
    if len(ranked) > end:
        params = {
            "q": applied["query"],
            "scope": applied["scope"],
            "list": applied["list_uuid"],
            "sort": sort,
            "offset": end,
            "above": _digest(ranked[:end], counts),
            # No row when they all went since they were ranked. The digest
            # stands for them still, so the next page starts from the top.
            "section": section(persons[-1]) if persons else "",
        }
        query = urlencode({name: value for name, value in params.items() if value})
        next_url = f"{reverse('people_ui:index')}?{query}"
    shown = request.GET.get("section", "") if offset else ""
    return {
        "groups_of_persons": _grouped(persons, section, shown),
        "from_top": not offset,
        "next_url": next_url,
        "sort": sort,
        **applied,
    }


@prefetchable
@login_required
@ensure_csrf_cookie
def index(request):
    if request.headers.get("X-Alpine-Request"):
        context = _list_context(
            request,
            offset=_row_count(request, "offset"),
            rows=_row_count(request, "rows"),
        )
        return render(request, "people/ui/partials/person_list.html", context)
    context = _list_context(request)
    lists = user_person_lists(request.user).annotate(member_count=Count("members"))
    panel_person = parse_uuid_or_none(request.GET.get("person", ""))
    context.update(
        {
            "lists_data": [
                {
                    "uuid": str(person_list.uuid),
                    "name": person_list.name,
                    "member_count": person_list.member_count,
                    "scope": scope_label(person_list),
                }
                for person_list in lists
            ],
            "groups_data": _groups_data(request.user),
            "sort_choices": SORT_CHOICES,
            # The export dialog counts what a choice covers without a request.
            "mine_count": user_persons(request.user).filter(owner=request.user).count(),
            # Echoed into the page as the contact to open: a malformed value
            # would have the shell ask for a panel that can only 404, leaving
            # an empty panel open behind an error toast.
            "panel_person_uuid": str(panel_person or ""),
        }
    )
    return render(request, "people/ui/index.html", context)


def _groups_data(user):
    """Every group of the user with its contact count: the sidebar shows the
    ones holding contacts, the dialogs offer them all."""
    groups = user.groups.annotate(person_count=Count("persons")).order_by("name")
    return [
        {"id": group.id, "name": group.name, "person_count": group.person_count}
        for group in groups
    ]


@login_required
def person_panel(request, uuid):
    person = reachable_person(request.user, uuid)
    if person is None:
        raise Http404
    # A list only accepts members of its own scope, so offering the lists of
    # another scope would offer a membership the API refuses.
    lists = user_person_lists(request.user).filter(
        owner=person.owner, group=person.group
    )
    member_of = set(person.lists.values_list("uuid", flat=True))
    context = {
        "person_data": PersonSerializer(person, context={"request": request}).data,
        "actions": actions_for(request.user, [person])[str(person.uuid)],
        "lists_data": [
            {
                "uuid": str(person_list.uuid),
                "name": person_list.name,
                "member": person_list.uuid in member_of,
            }
            for person_list in lists
        ],
        "groups_data": _groups_data(request.user),
        "entry_kinds": ENTRY_KINDS,
        "sections": render_sections(request, request.user, person),
    }
    return render(request, "people/ui/partials/person_panel.html", context)
