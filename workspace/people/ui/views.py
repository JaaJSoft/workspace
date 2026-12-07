import unicodedata
from itertools import groupby

from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import capfirst
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.exceptions import ValidationError

from workspace.common.prefetch import prefetchable
from workspace.common.text import fold_text
from workspace.common.uuids import parse_uuid_or_none
from workspace.people.actions import actions_for
from workspace.people.message_counts import message_count_registry
from workspace.people.models import ADDRESS_TYPES, EMAIL_TYPES, PHONE_TYPES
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

ENTRY_TYPE_LABELS = {
    "home": pgettext_lazy("contact detail type", "Home"),
    "work": pgettext_lazy("contact detail type", "Work"),
    "cell": pgettext_lazy("contact detail type", "Cell"),
    "fax": pgettext_lazy("contact detail type", "Fax"),
    "other": pgettext_lazy("contact detail type", "Other"),
}


def _typed(types):
    return [(value, ENTRY_TYPE_LABELS[value]) for value in types]


ENTRY_KINDS = [
    ("emails", _("Emails"), _typed(EMAIL_TYPES)),
    ("phones", _("Phones"), _typed(PHONE_TYPES)),
    ("addresses", _("Addresses"), _typed(ADDRESS_TYPES)),
]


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
    """The bucket a person falls in: an accent-folded initial, or ``#``."""
    first = unicodedata.normalize("NFKD", person.display_name[:1])[:1].upper()
    return first if first.isalpha() else "#"


def _display_sort_key(person):
    # Bucketing and ordering must come from the same function, so the headers
    # can never repeat: a database collation sorts `Zoe` before `alain` on
    # SQLite and interleaves accents on PostgreSQL, either of which splits a
    # letter into several groups.
    letter = _letter(person)
    return (letter == "#", letter, person.display_name.casefold())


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
    return qs.order_by("display_name", "uuid"), applied


def _grouped(persons, section):
    """``[(header, persons)]``: *persons* cut wherever *section* changes."""
    return [(header, list(items)) for header, items in groupby(persons, key=section)]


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


def _count_section(person):
    if person.message_count >= 100:
        return gettext("100 messages or more")
    if person.message_count >= 10:
        return gettext("10 to 99 messages")
    if person.message_count >= 1:
        return gettext("1 to 9 messages")
    return gettext("No messages")


def _addresses(person):
    return {
        entry["value"].strip().lower()
        for entry in person.emails or []
        if isinstance(entry, dict) and str(entry.get("value", "")).strip()
    }


def _by_message_count(user, persons):
    """*persons* most contacted first, each carrying its ``message_count``:
    the messages exchanged with any of its addresses."""
    addresses = {person.uuid: _addresses(person) for person in persons}
    counts = message_count_registry.counts(
        user, set().union(*addresses.values()) if addresses else set()
    )
    for person in persons:
        person.message_count = sum(counts[a] for a in addresses[person.uuid])
    return sorted(
        persons, key=lambda p: (-p.message_count, *_display_sort_key(p), p.uuid)
    )


def _sort(request):
    """The order the request asks for, else the one the user chose last."""
    asked = request.GET.get("sort", "")
    return asked if asked in SORTS else preferred_sort(request.user)


def _list_context(request):
    qs, applied = _filtered_persons(request)
    sort = _sort(request)
    if sort == RECENTLY_ADDED:
        persons = list(
            qs.order_by("-created_at", "-uuid").only(*ROW_FIELDS, "created_at")
        )
        section = _added_section(timezone.localdate())
    elif sort == MOST_CONTACTED:
        persons = _by_message_count(request.user, list(qs))
        section = _count_section
    else:
        persons = sorted(qs, key=_display_sort_key)
        section = _letter
    return {
        "groups_of_persons": _grouped(persons, section),
        "person_count": len(persons),
        "sort": sort,
        **applied,
    }


@prefetchable
@login_required
@ensure_csrf_cookie
def index(request):
    context = _list_context(request)
    if request.headers.get("X-Alpine-Request"):
        return render(request, "people/ui/partials/person_list.html", context)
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
