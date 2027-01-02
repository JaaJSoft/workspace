"""The search box's language: operators such as ``from:`` and ``has:attachment``
taken out of a query, the words left going to the full-text index."""

from dataclasses import dataclass, field
from datetime import date, datetime

import regex
from django.db.models import Q
from django.utils.translation import gettext as _

from workspace.common.datetimes import local_date_range

from ..models import MailFolder, MailMessageLabel
from ..queries import merged_group_ids

# `name:value`, the value quoted when it holds spaces; any other run of
# non-blank characters is a word. A quoted phrase is words like any other:
# the full-text index matches each of them.
_TOKEN_RE = regex.compile(r'(?P<name>\w+):(?:"(?P<quoted>[^"]*)"|(?P<bare>\S+))|\S+')

_DAY_FORMATS = ("%Y-%m-%d", "%Y/%m/%d")
# Past either end, the bounds of a day in some timezone fall outside what a
# datetime can hold.
_EARLIEST_DAY = date(1900, 1, 1)
_LATEST_DAY = date(9998, 12, 31)

# The operators that take several values, one matching is enough.
_LISTED = ("from", "to", "label", "in")
OPERATORS = (*_LISTED, "after", "before", "has", "is")


class QueryError(ValueError):
    """A known operator with a value it cannot take."""


@dataclass(frozen=True)
class MailQuery:
    text: str = ""
    senders: tuple[str, ...] = ()
    recipients: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()
    after: date | None = None
    before: date | None = None
    flags: frozenset[str] = field(default_factory=frozenset)

    @property
    def names_a_place(self):
        """Whether the query says where to look, a folder or a label."""
        return bool(self.folders or self.labels)


def _day(name, value):
    for day_format in _DAY_FORMATS:
        try:
            day = datetime.strptime(value, day_format).date()
        except ValueError:
            continue
        if _EARLIEST_DAY <= day <= _LATEST_DAY:
            return day
        break
    raise QueryError(
        _("%(operator)s takes a day, such as %(operator)s2026-12-31.")
        % {"operator": f"{name}:"}
    )


def _flag(name, value, known):
    if value not in known:
        raise QueryError(
            _("%(operator)s takes one of: %(values)s.")
            % {"operator": f"{name}:", "values": ", ".join(sorted(set(known.values())))}
        )
    return known[value]


_HAS = {"attachment": "attachment", "attachments": "attachment"}
_IS = {"unread": "unread", "starred": "starred"}


def parse_query(query):
    """*query* split into its operators and the words left, or QueryError.

    An unknown ``name:value`` stays words, so a time (``10:30``) or a link
    is still searched for. ``from:``, ``to:``, ``label:`` or ``in:`` given
    twice matches either value; each ``has:`` and ``is:`` must hold; a second
    ``after:`` or ``before:`` replaces the first.
    """
    words = []
    lists = {name: [] for name in _LISTED}
    after = before = None
    flags = set()
    for match in _TOKEN_RE.finditer(query or ""):
        name = (match["name"] or "").lower()
        value = match["quoted"] if match["quoted"] is not None else match["bare"]
        if name in lists:
            if value.strip():
                lists[name].append(value.strip())
        elif name == "after":
            after = _day(name, value)
        elif name == "before":
            before = _day(name, value)
        elif name == "has":
            flags.add(_flag(name, value.lower(), _HAS))
        elif name == "is":
            flags.add(_flag(name, value.lower(), _IS))
        else:
            words.append(match[0])
    return MailQuery(
        text=" ".join(words),
        senders=tuple(lists["from"]),
        recipients=tuple(lists["to"]),
        labels=tuple(lists["label"]),
        folders=tuple(lists["in"]),
        after=after,
        before=before,
        flags=frozenset(flags),
    )


def _any(columns, values):
    found = Q()
    for value in values:
        for column in columns:
            found |= Q(**{f"{column}__ficontains": value})
    return found


def narrow(messages, query, *, folders, labels, tz):
    """*messages* narrowed by the operators of *query*.

    *folders* and *labels* are the caller's, which ``in:`` and ``label:``
    pick from; *tz* is the zone the days of ``after:`` and ``before:`` are
    read in. The words of the query are left to the caller.
    """
    if query.senders:
        messages = messages.filter(_any(("from_email", "from_name"), query.senders))
    if query.recipients:
        messages = messages.filter(_any(("recipients_text",), query.recipients))
    if query.after:
        start, _end = local_date_range(query.after, query.after, tz)
        messages = messages.filter(date__gte=start)
    if query.before:
        _start, end = local_date_range(query.before, query.before, tz)
        messages = messages.filter(date__lt=end)
    if "attachment" in query.flags:
        messages = messages.filter(has_attachments=True)
    if "unread" in query.flags:
        messages = messages.filter(is_read=False)
    if "starred" in query.flags:
        messages = messages.filter(is_starred=True)
    if query.labels:
        messages = labelled(messages, named_labels(labels, query.labels))
    if query.folders:
        messages = messages.filter(
            folder_id__in=merged_group_ids(_searched_folders(folders, query.folders))
        )
    return messages


def labelled(messages, labels):
    """The *messages* holding one of *labels*, rows or ids."""
    # A subquery rather than a join: a message holding two of the labels
    # would otherwise come back twice.
    held = MailMessageLabel.objects.filter(label__in=labels)
    return messages.filter(pk__in=held.values("message_id"))


def named_labels(labels, names):
    """The *labels* called one of *names*, ignoring case and accents."""
    named = Q()
    for name in names:
        named |= Q(name__fiexact=name)
    return labels.filter(named)


def named_folders(folders, names):
    """The *folders* called one of *names*: by the whole path or by the name
    the folder shows, ignoring case and accents."""
    named = Q()
    for name in names:
        named |= Q(name__fiexact=name) | Q(display_name__fiexact=name)
    return folders.filter(named)


# What `in:` takes for a kind of folder: every kind but the folders of the
# user's own.
_FOLDER_KINDS = {
    value
    for value, _label in MailFolder.FolderType.choices
    if value != MailFolder.FolderType.OTHER
}


def _searched_folders(folders, names):
    """What `in:` designates: the folders called so, and for a kind of folder
    (``in:sent``) that folder in every account, whatever its server calls it."""
    kinds = {name.lower() for name in names} & _FOLDER_KINDS
    return named_folders(folders, names) | folders.filter(folder_type__in=kinds)
