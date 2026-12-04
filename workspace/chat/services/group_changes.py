"""Saying what changed about a conversation: who is in it, who manages it,
what it is called.

Each change is announced to the people it concerns, the one brought in or
taken out included, and a group keeps a line of it among its messages. The
services that make the change call these once it is written, inside its
transaction.
"""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import translation

from workspace.core.events import emit

from ..events import MemberAdded, MemberLeft, MemberRemoved, MemberUpdated
from ..models import Conversation, Message
from .conversations import member_user_ids
from .posting import post_message
from .system_messages import (
    MEMBER_ADDED,
    MEMBER_LEFT,
    MEMBER_REMOVED,
    RENAMED,
    ROLE_CHANGED,
    named,
    system_message_label,
)


def _keep_line(conversation, author, kind, **facts):
    """Add the line of a change to the messages of a group.

    It moves no unread counter and rings no bell. A message needs an author:
    whoever made the change, or the member it is about when nobody did.
    """
    if conversation.kind != Conversation.Kind.GROUP:
        return
    tool_data = {"type": kind, **facts}
    # The body is what a reader without the facts falls back on (the API,
    # an export): stored once, so in the instance's language.
    with translation.override(settings.LANGUAGE_CODE):
        body = system_message_label(tool_data)
    post_message(
        conversation,
        author,
        body,
        deliver=False,
        kind=Message.Kind.SYSTEM,
        tool_data=tool_data,
    )


def member_added(membership, by=None):
    """*membership* started, or started again. *by* is who brought them in."""
    emit(MemberAdded, membership, actor=by)
    _keep_line(
        membership.conversation,
        by or membership.user,
        MEMBER_ADDED,
        users=[named(membership.user)],
        by=named(by),
    )


def member_gone(membership, by=None):
    """*membership* ended: its member left, or *by* took them out."""
    member = membership.user
    if by is not None and by.pk == member.pk:
        emit(MemberLeft, membership, actor=member)
        _keep_line(membership.conversation, member, MEMBER_LEFT, user=named(member))
        return
    emit(MemberRemoved, membership, actor=by)
    _keep_line(
        membership.conversation,
        by or member,
        MEMBER_REMOVED,
        users=[named(member)],
        by=named(by),
    )


def role_changed(membership, by=None):
    """*membership* got the role it now carries. Without *by* the group
    handed itself over: its last admin went."""
    emit(MemberUpdated, membership, actor=by)
    _keep_line(
        membership.conversation,
        by or membership.user,
        ROLE_CHANGED,
        user=named(membership.user),
        role=membership.role,
        by=named(by),
    )


def renamed(conversation, by):
    _keep_line(conversation, by, RENAMED, title=conversation.title, by=named(by))


def members_synced(conversation, joined, gone):
    """Say who the groups a conversation follows brought in and took out.

    One event per member, and one line for those who came and one for those
    who went, however many: a group of fifty attached at once is one line.
    """
    if not joined and not gone:
        return
    joined = sorted(joined, key=lambda membership: membership.user_id)
    gone = sorted(gone, key=lambda membership: membership.user_id)
    users = get_user_model().objects.in_bulk(
        [membership.user_id for membership in (*joined, *gone)]
    )
    for membership in (*joined, *gone):
        membership.user = users[membership.user_id]
    # Read once, with the rows as this transaction leaves them, instead of
    # once per event when it commits.
    told = {
        *member_user_ids(conversation.pk),
        *(membership.user_id for membership in gone),
    }
    for membership in joined:
        emit(MemberAdded, membership, to=told)
    for membership in gone:
        emit(MemberRemoved, membership, to=told)
    for kind, memberships in ((MEMBER_ADDED, joined), (MEMBER_REMOVED, gone)):
        if memberships:
            _keep_line(
                conversation,
                memberships[0].user,
                kind,
                users=[named(membership.user) for membership in memberships],
                by=None,
            )
