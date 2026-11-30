"""Suggestions for the composer's recipient fields.

Three sources, in this order: the persons of the user's address book, the
workspace accounts, then the correspondents derived from message history.
An address shows up once, under the first source that has it.
"""

from collections import Counter, defaultdict

from django.contrib.auth import get_user_model
from django.db.models import Q

from workspace.common.text import fold_text
from workspace.people.queries import user_persons
from workspace.users.queries import search_people

from ..models import MailMessage

PERSON_LIMIT = 8
ACCOUNT_LIMIT = 5
HISTORY_LIMIT = 15
# Messages scanned for correspondents, most recent first.
HISTORY_SCAN = 500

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


def history_suggestions(account_filter, query):
    """Correspondents of the messages ``account_filter`` selects, most frequent first."""
    needle = fold_text(query)
    rows = (
        MailMessage.objects.filter(account_filter, deleted_at__isnull=True)
        .filter(
            Q(from_email__ficontains=query)
            | Q(from_name__ficontains=query)
            | Q(recipients_text__ficontains=query)
        )
        .order_by("-date")
        .values("from_email", "from_name", "to_addresses", "cc_addresses")[
            :HISTORY_SCAN
        ]
    )

    email_count = Counter()
    email_names = defaultdict(Counter)
    for row in rows:
        addresses = []
        if row["from_email"]:
            addresses.append({"name": row["from_name"], "email": row["from_email"]})
        for field in (row["to_addresses"], row["cc_addresses"]):
            if isinstance(field, list):
                addresses.extend(
                    a for a in field if isinstance(a, dict) and a.get("email")
                )

        for addr in addresses:
            email = addr["email"].strip().lower()
            name = (addr.get("name") or "").strip()
            # The message matched, but each of its addresses must match too.
            if needle not in fold_text(email) and needle not in fold_text(name):
                continue
            email_count[email] += 1
            if name:
                email_names[email][name] += 1

    results = []
    for email, count in email_count.most_common():
        name_counter = email_names.get(email)
        name = name_counter.most_common(1)[0][0] if name_counter else ""
        results.append(
            _suggestion(TYPE_HISTORY, name, [{"value": email, "type": ""}], count=count)
        )
    return results


def recipient_suggestions(user, query, account_filter):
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

    history = [
        h for h in history_suggestions(account_filter, query) if address(h) not in taken
    ]
    return [*persons, *accounts, *history[:HISTORY_LIMIT]]
