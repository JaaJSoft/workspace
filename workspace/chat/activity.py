from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils.translation import gettext

from workspace.common.datetimes import local_date_range
from workspace.core.activity_registry import ActivityProvider, UsageHeadline


class ChatActivityProvider(ActivityProvider):
    @staticmethod
    def _visible_conversation_ids(user_id, viewer_id):
        """The conversations the reader of this feed is in, or None for no filter.

        The reader is the viewer, or the user themselves on their own view: a
        group they created and then left is no longer theirs to see.
        """
        from workspace.chat.services.conversations import user_conversation_ids

        reader_id = viewer_id if viewer_id is not None else user_id
        if reader_id is None:
            return None
        return user_conversation_ids(reader_id)

    def _base_qs(self, user_id, viewer_id):
        from workspace.chat.models import Conversation

        qs = Conversation.objects.filter(kind=Conversation.Kind.GROUP)
        if user_id is not None:
            qs = qs.filter(created_by_id=user_id)
        visible = self._visible_conversation_ids(user_id, viewer_id)
        if visible is not None:
            qs = qs.filter(pk__in=visible)
        return qs

    def get_daily_counts(self, user_id, date_from, date_to, *, viewer_id=None):
        start, end = local_date_range(date_from, date_to)
        qs = self._base_qs(user_id, viewer_id).filter(
            created_at__gte=start,
            created_at__lt=end,
        )
        rows = (
            qs.annotate(day=TruncDate("created_at"))
            .values("day")
            .annotate(
                count=Count("pk"),
            )
            .order_by("day")
        )
        return {row["day"]: row["count"] for row in rows}

    def get_recent_events(
        self, user_id, limit=10, offset=0, *, viewer_id=None, exclude_actor_id=None
    ):
        qs = self._base_qs(user_id, viewer_id)
        if exclude_actor_id is not None:
            qs = qs.exclude(created_by_id=exclude_actor_id)
        qs = qs.select_related(
            "created_by",
        ).order_by("-created_at")[offset : offset + limit]

        events = []
        for conv in qs:
            events.append(
                {
                    "icon": "message-circle-plus",
                    "label": gettext("Group created"),
                    "description": conv.title or gettext("Untitled group"),
                    "timestamp": conv.created_at,
                    "url": f"/chat/{conv.pk}",
                    "actor": {
                        "id": conv.created_by_id,
                        "username": conv.created_by.username,
                        "full_name": conv.created_by.get_full_name(),
                    },
                }
            )
        return events

    def get_stats(self, user_id, *, viewer_id=None):
        from workspace.chat.models import ConversationMember, Message

        visible_convs = self._visible_conversation_ids(user_id, viewer_id)

        conv_filter = {}
        if user_id is not None:
            conv_filter["user_id"] = user_id
        conv_qs = ConversationMember.objects.filter(
            left_at__isnull=True,
            **conv_filter,
        )
        if visible_convs is not None:
            conv_qs = conv_qs.filter(conversation_id__in=visible_convs)
        conv_count = conv_qs.count()

        msg_qs = Message.objects.filter(deleted_at__isnull=True, kind=Message.Kind.USER)
        if user_id is not None:
            msg_qs = msg_qs.filter(author_id=user_id)
        if visible_convs is not None:
            msg_qs = msg_qs.filter(conversation_id__in=visible_convs)
        msg_count = msg_qs.count()

        return {
            "total_messages": msg_count,
            "active_conversations": conv_count,
        }

    def get_headline(self, stats):
        return UsageHeadline(stats["total_messages"], gettext("Messages"))
