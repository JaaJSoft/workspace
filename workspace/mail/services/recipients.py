"""Suggestions for the composer's recipient fields.

Three sources, in this order: the persons of the user's address book, the
workspace accounts, then the addresses the mail accounts exchanged messages
with (``services/correspondents.py``).
An address shows up once, under the first source that has it.
"""

from django.contrib.auth import get_user_model
from django.db.models import Count, F, Max, Q, Sum

from workspace.common.text import fold_text
from workspace.people.queries import user_persons
from workspace.users.queries import search_people

PERSON_LIMIT = 8
ACCOUNT_LIMIT = 5
HISTORY_LIMIT = 15

TYPE_PERSON = "person"
TYPE_ACCOUNT = "account"
TYPE_HISTORY = "history"


def _suggestion(type, name, emails, person=None, user=None, avatar_url=None, count=0):
    """One suggestion, the same keys whatever its source."""
    return {
        "type": type,
        "name": name,
        "emails": emails,
        "person": person,
        "user": user,
        "avatar_url": avatar_url,
        "count": count,
    }


def _person_suggestion(person, needle):
    emails = [e for e in person.emails or [] if e.get("value")]
    # The address the query names comes first: it is the one being typed.
    folded = fold_text(needle)
    emails.sort(key=lambda e: folded not in fold_text(e["value"]))
    return _suggestion(
        TYPE_PERSON,
        person.display_name,
        [{"value": e["value"], "type": e.get("type", "")} for e in emails],
        person=person.uuid,
        # The id for now: person_suggestions loads the accounts in one query.
        user=person.linked_user_id,
        avatar_url=(
            f"/api/v1/people/{person.uuid}/avatar?v={int(person.updated_at.timestamp())}"
            if person.has_avatar
            else None
        ),
    )


def person_suggestions(user, needle):
    persons = user_persons(user).filter(search_text__contains=fold_text(needle))
    suggestions = []
    # A person without an email cannot be a recipient; scan a little past the
    # limit so a few of them do not empty the section.
    for person in persons[: PERSON_LIMIT * 3]:
        if any(e.get("value") for e in person.emails or []):
            suggestions.append(_person_suggestion(person, needle))
            if len(suggestions) == PERSON_LIMIT:
                break
    linked = get_user_model().objects.in_bulk(
        [s["user"] for s in suggestions if s["user"] is not None]
    )
    for suggestion in suggestions:
        suggestion["user"] = linked.get(suggestion["user"])
    return suggestions


def account_suggestions(user, query):
    return [
        _suggestion(
            TYPE_ACCOUNT,
            account.get_full_name() or account.username,
            [{"value": account.email, "type": ""}],
            user=account,
        )
        for account in search_people(
            query, requesting_user=user, limit=ACCOUNT_LIMIT, with_email=True
        )
    ]


def history_suggestions(correspondents, query, limit):
    """The *limit* rows of ``correspondents`` holding *query* with the most
    messages, an address of several accounts once and equals latest first."""
    # Accounts can name an address differently: one match is enough to find
    # it, and its count and name are those of all its rows.
    matches = Q(email__ficontains=query) | Q(name__ficontains=query)
    counts = dict(
        correspondents.values("email")
        .annotate(
            count=Sum("message_count"),
            last=Max("last_message_at"),
            matching=Count("pk", filter=matches),
        )
        .filter(matching__gt=0)
        .order_by("-count", F("last").desc(nulls_last=True), "email")
        .values_list("email", "count")[:limit]
    )
    # Ascending, so the account with the most messages names the address.
    names = dict(
        correspondents.filter(email__in=list(counts))
        .exclude(name="")
        .order_by("message_count", "uuid")
        .values_list("email", "name")
    )
    return [
        _suggestion(
            TYPE_HISTORY,
            names.get(email, ""),
            [{"value": email, "type": ""}],
            count=count,
        )
        for email, count in counts.items()
    ]


def recipient_suggestions(user, query, correspondents):
    needle = query.lower()
    persons = person_suggestions(user, needle)
    taken = {e["value"].lower() for p in persons for e in p["emails"]}
    linked = {p["user"].pk for p in persons if p["user"] is not None}

    def address(suggestion):
        return suggestion["emails"][0]["value"].lower()

    accounts = [
        a
        for a in account_suggestions(user, query)
        if a["user"].pk not in linked and address(a) not in taken
    ]
    taken.update(address(a) for a in accounts)

    history = history_suggestions(
        correspondents.exclude(email__in=taken), query, HISTORY_LIMIT
    )
    return [*persons, *accounts, *history]
