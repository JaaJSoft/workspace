"""Membership sync for group-linked conversations, and the announcement of
a conversation that is deleted.

Wired in apps.ChatConfig.ready(). The group pre_delete handler exists because
the SQL cascade on the M2M through table does not fire m2m_changed.
"""

from django.contrib.auth import get_user_model
from django.db.models import QuerySet


def _resync_group_conversations(group_ids):
    from .models import Conversation
    from .services.group_sync import resync_conversation_members

    conversations = (
        Conversation.objects.filter(groups__in=group_ids)
        .distinct()
        .prefetch_related("groups")
    )
    for conversation in conversations:
        resync_conversation_members(conversation)


def sync_on_user_groups_changed(sender, instance, action, pk_set, reverse, **kwargs):
    # forward clear: the affected groups are only known before the rows vanish
    if action == "pre_clear" and not reverse:
        instance._chat_groups_before_clear = list(
            instance.groups.values_list("pk", flat=True)
        )
        return
    if action not in ("post_add", "post_remove", "post_clear"):
        return
    if reverse:
        group_ids = [instance.pk]
    elif action == "post_clear":
        group_ids = getattr(instance, "_chat_groups_before_clear", [])
    else:
        group_ids = list(pk_set or [])
    if group_ids:
        _resync_group_conversations(group_ids)


def _accounts_going(origin):
    """Ids of the accounts the deletion started from, if it started from any."""
    User = get_user_model()
    if isinstance(origin, User):
        return {origin.pk}
    if isinstance(origin, QuerySet) and issubclass(origin.model, User):
        return set(origin.values_list("pk", flat=True))
    return set()


def handle_conversation_pre_delete(sender, instance, origin, **kwargs):
    """Every way a conversation goes crosses here: with its last group, with
    the account of whoever made it, purged once abandoned. Before the
    deletion: its members are the first rows to go."""
    from workspace.calls.services.calls import discard

    from .services.call_source import ConversationCalls
    from .services.conversations import announce_deleted

    announce_deleted(instance.pk, but=_accounts_going(origin))
    discard(ConversationCalls.slug, instance.pk)


def handle_group_pre_delete(sender, instance, **kwargs):
    from .services.group_sync import resync_conversation_members

    for conversation in instance.conversations.all():
        if conversation.groups.exclude(pk=instance.pk).exists():
            conversation.groups.remove(instance)
            resync_conversation_members(conversation)
        else:
            conversation.delete()
