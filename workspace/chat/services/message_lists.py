"""The server-rendered message lists: a conversation's flow and a thread.

Both page with the shared ``ListPagination``, oldest message first. Counting from the oldest end keeps every offset still while the
conversation lives: a new message lands past the end, and a deleted one stays
in the flow as its placeholder. Offsets counted from the newest end would move
by one on every arrival, and the next older page would repeat a message.

A request without an ``offset`` opens the list on its last page, or on the
page holding ``?message=`` when that message is in the list.
"""

from django.core.exceptions import BadRequest
from django.db.models import Q
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request

from workspace.common.pagination import ListPagination
from workspace.common.uuids import parse_uuid_or_none

PAGE_SIZE = 50


def find_message(scope, raw):
    """The message ``raw`` names within *scope*, or None.

    A message outside *scope* - another conversation, another thread - is None
    exactly like one that does not exist, so a link never tells them apart.
    """
    uuid = parse_uuid_or_none(raw)
    if uuid is None:
        return None
    return (
        scope.filter(uuid=uuid)
        .only("uuid", "created_at", "thread_root_id", "conversation_id")
        .first()
    )


def _older_than(message):
    """The messages before *message* in the order of a list."""
    return Q(created_at__lt=message.created_at) | Q(
        created_at=message.created_at, uuid__lt=message.uuid
    )


def message_before(scope, message):
    """The message right before *message* in *scope*, with its author, or None."""
    return (
        scope.filter(_older_than(message))
        .select_related("author")
        .order_by("-created_at", "-uuid")
        .first()
    )


def _opening_offset(qs, anchor, first):
    def offset(limit):
        if first is not None:
            return qs.filter(_older_than(first)).count()
        if anchor is None:
            return max(0, qs.count() - limit)
        return max(0, qs.filter(_older_than(anchor)).count() - limit // 2)

    return offset


def page_messages(request, qs, anchor=None, *, first=None):
    """One page of *qs* in chronological order, and the paginator that cut it.

    ``anchor`` is the message a list without an ``offset`` opens on, half a
    page from the top; without one it opens on the last page. ``first`` is
    the message the page starts with instead.
    """
    qs = qs.order_by("created_at", "uuid")
    paginator = ListPagination()
    paginator.default_limit = PAGE_SIZE
    try:
        page = paginator.paginate_queryset(
            qs, Request(request), default_offset=_opening_offset(qs, anchor, first)
        )
    except ValidationError:
        # These lists are pages, not API views: nothing would turn the
        # paginator's refusal of a limit or an offset into its 400.
        raise BadRequest("Invalid limit or offset.") from None
    return page, paginator
