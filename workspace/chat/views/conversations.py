from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Max, Min
from django.http import Http404
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListCreateAPIView,
    RetrieveUpdateAPIView,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict
from workspace.common.mixins import CacheControlMixin
from workspace.common.serializers import unreachable
from workspace.common.task_priority import INTERACTIVE_PRIORITY
from workspace.common.views import LinkView, ReorderView
from workspace.users.queries import nameable_groups

from ..filters import ConversationFilter
from ..models import Conversation, ConversationMember, Message, Reaction
from ..serializers import (
    UNREAD_COUNTS_SCHEMA,
    ConversationCreateSerializer,
    ConversationMemberSerializer,
    ConversationSerializer,
    ConversationStatsSerializer,
    ConversationUpdateSerializer,
    MemberAddSerializer,
    MemberUpdateSerializer,
)
from ..services import bot_replies, pins
from ..services.conversation_rows import (
    conversation_row,
    listed_conversations,
    with_reader_state,
)
from ..services.conversations import (
    active_members_queryset,
    bots_out_of_reach,
    can_add_users,
    can_join_group,
    end_membership,
    get_unread_counts,
    is_bot_conversation,
    set_member_role,
    start_conversation,
    update_conversation,
)
from ..services.group_sync import create_group_conversation, is_group_linked
from ..services.members import add_member
from ..services.reading import mark_all_conversations_read, mark_conversation_read
from ..services.temporary import keep_conversation
from ..services.typing import started_typing
from .context import (
    GROUP_ADMINS_ONLY,
    ConversationMixin,
    require_group_admin,
    wrong_kind,
)

User = get_user_model()

BOTS_ONLY_IN_DIRECT_CONVERSATIONS = gettext_lazy(
    "Bots can only be in a direct conversation."
)
TEMPORARY_WITH_A_BOT = gettext_lazy("Only a conversation with a bot can be temporary.")
FOLLOWS_ITS_GROUPS = gettext_lazy(
    "Members of a group-linked conversation are managed through its groups."
)


def _people(request, ids, field):
    """The active users *ids* name, for a caller who may bring each of them in.

    One id naming nobody, or a bot the caller may not use, refuses the field
    in the words an unknown id gets.
    """
    users = {
        user.pk: user
        for user in User.objects.filter(pk__in=ids, is_active=True).select_related(
            "bot_profile"
        )
    }
    refused = bots_out_of_reach(request.user, users.values())
    for user_id in ids:
        if user_id not in users or user_id in refused:
            raise unreachable(field)
    return [users[user_id] for user_id in dict.fromkeys(ids)]


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    get=extend_schema(
        summary="List the conversations the caller is in",
        description=(
            "Most recently active first. The temporary ones are left out: each "
            "is reached by its uuid."
        ),
    ),
    post=extend_schema(
        summary="Start a conversation",
        description=(
            "One member is a direct message: the one the two people already "
            "have is answered with 200 instead of a new one. Several members "
            "make a group, and `groups` a conversation whose members follow "
            "those groups."
        ),
        request=ConversationCreateSerializer,
        responses={201: ConversationSerializer, 200: ConversationSerializer},
    ),
)
class ConversationListView(CacheControlMixin, ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    queryset = Conversation.objects.none()
    serializer_class = ConversationSerializer
    filterset_class = ConversationFilter

    def get_queryset(self):
        return listed_conversations(self.request.user).filter(is_temporary=False)

    def paginate_queryset(self, queryset):
        return with_reader_state(self.request.user, super().paginate_queryset(queryset))

    def create(self, request, *args, **kwargs):
        body = ConversationCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        title = body.validated_data["title"].strip()
        is_temporary = body.validated_data["is_temporary"]
        created = True
        with transaction.atomic():
            if body.validated_data.get("groups"):
                if is_temporary:
                    raise ValidationError({"is_temporary": [TEMPORARY_WITH_A_BOT]})
                conversation = self._follow_groups(body.validated_data["groups"], title)
            else:
                conversation, created = self._between(
                    body.validated_data["members"], title, is_temporary
                )
        row = conversation_row(request.user, conversation.pk)
        return Response(
            self.get_serializer(row).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    def _follow_groups(self, ids, title):
        groups = {
            g.pk: g for g in nameable_groups(self.request.user).filter(pk__in=ids)
        }
        for group_id in ids:
            if group_id not in groups:
                raise unreachable("groups")
        # In the order asked: a blank title falls back on the first group's name.
        ordered = [groups[group_id] for group_id in dict.fromkeys(ids)]
        return create_group_conversation(self.request.user, ordered, title)

    def _between(self, ids, title, is_temporary):
        others = _people(self.request, ids, "members")
        if len(others) > 1 and not can_join_group(others):
            raise ValidationError({"members": [BOTS_ONLY_IN_DIRECT_CONVERSATIONS]})
        if len(others) == 1 and others[0].id == self.request.user.id:
            raise ValidationError(
                {"members": [_("A direct message needs someone else.")]}
            )
        if is_temporary and not (
            len(others) == 1 and hasattr(others[0], "bot_profile")
        ):
            raise ValidationError({"is_temporary": [TEMPORARY_WITH_A_BOT]})
        return start_conversation(self.request.user, others, title, is_temporary)


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    get=extend_schema(summary="Get a conversation"),
    patch=extend_schema(
        summary="Rename, describe or keep a conversation",
        description=(
            "In a group, admins only. A direct message has no title. "
            "`is_temporary: false` keeps a temporary conversation."
        ),
        request=ConversationUpdateSerializer,
        responses=ConversationSerializer,
    ),
)
class ConversationDetailView(ConversationMixin, RetrieveUpdateAPIView):
    queryset = Conversation.objects.none()
    serializer_class = ConversationSerializer
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        row = conversation_row(self.request.user, self.conversation_uuid)
        if row is None:
            raise Http404
        return row

    def update(self, request, *args, **kwargs):
        conversation = self.get_object()
        is_group = conversation.kind == Conversation.Kind.GROUP
        if is_group and self.membership.role != ConversationMember.Role.ADMIN:
            raise PermissionDenied(GROUP_ADMINS_ONLY)
        body = ConversationUpdateSerializer(data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        changes = body.validated_data
        is_kept = "is_temporary" in changes
        changes.pop("is_temporary", None)
        # A title belongs to groups and bot conversations; a description to all.
        if "title" in changes and not is_group:
            if not is_bot_conversation(conversation.pk):
                raise ValidationError(
                    {"title": [_("Only group conversations can be renamed.")]}
                )
        update_conversation(conversation, changes, by=request.user)
        if is_kept:
            keep_conversation(conversation.pk, by=request.user)
        return Response(self.get_serializer(self.get_object()).data)


@extend_schema(tags=["Chat - Conversations"])
class ConversationStatsView(ConversationMixin, APIView):
    @extend_schema(
        summary="Count the messages of a conversation",
        responses=ConversationStatsSerializer,
    )
    def get(self, request, conversation_uuid):
        # What its people wrote: a line the conversation keeps of a call or
        # of a member coming in is nobody's message.
        messages = Message.objects.filter(
            conversation_id=conversation_uuid,
            deleted_at__isnull=True,
            kind=Message.Kind.USER,
        )
        stats = messages.aggregate(
            message_count=Count("uuid"),
            first_message_at=Min("created_at"),
            last_message_at=Max("created_at"),
        )
        per_author = dict(
            messages.values_list("author_id").annotate(count=Count("uuid"))
        )
        authors = User.objects.in_bulk(per_author)
        stats["reaction_count"] = Reaction.objects.filter(
            message__conversation_id=conversation_uuid,
            message__deleted_at__isnull=True,
            message__kind=Message.Kind.USER,
        ).count()
        stats["messages_per_member"] = sorted(
            (
                {"user": authors[author_id], "count": count}
                for author_id, count in per_author.items()
            ),
            key=lambda row: (-row["count"], row["user"].username),
        )
        return Response(ConversationStatsSerializer(stats).data)


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    get=extend_schema(summary="List the members of a conversation"),
    post=extend_schema(
        summary="Bring someone into a group",
        description=(
            "Group admins only. Answers 200 with the membership of someone "
            "who was already in."
        ),
        request=MemberAddSerializer,
        responses={
            201: ConversationMemberSerializer,
            200: ConversationMemberSerializer,
        },
    ),
)
class MemberListView(ConversationMixin, ListCreateAPIView):
    queryset = ConversationMember.objects.none()
    serializer_class = ConversationMemberSerializer

    def get_queryset(self):
        return active_members_queryset().filter(conversation_id=self.conversation_uuid)

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        require_group_admin(
            request.user,
            self.conversation_uuid,
            _("Can only add members to group conversations."),
        )
        conversation = Conversation.objects.get(pk=self.conversation_uuid)
        if is_group_linked(conversation.pk):
            raise PermissionDenied(FOLLOWS_ITS_GROUPS)
        body = MemberAddSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        user = body.validated_data["user"]
        if not can_add_users(request.user, [user]):
            raise unreachable("user")
        if not can_join_group([user]):
            raise ValidationError({"user": [BOTS_ONLY_IN_DIRECT_CONVERSATIONS]})
        member, added = add_member(conversation, user, by=request.user)
        return Response(
            self.get_serializer(self.get_queryset().get(pk=member.pk)).data,
            status=status.HTTP_201_CREATED if added else status.HTTP_200_OK,
        )


@extend_schema(tags=["Chat - Conversations"])
class MemberDetailView(ConversationMixin, GenericAPIView):
    queryset = ConversationMember.objects.none()
    serializer_class = ConversationMemberSerializer

    def _member(self, user_id):
        member = (
            active_members_queryset()
            .filter(conversation_id=self.conversation_uuid, user_id=user_id)
            .first()
        )
        if member is None:
            raise Http404
        return member

    def _require_group_admin(self):
        require_group_admin(
            self.request.user,
            self.conversation_uuid,
            _("Only group conversations have admins."),
        )

    @extend_schema(
        summary="Change a member's role, or one's own notification level",
        description=(
            "`role` is for group admins. `notification_level` is each "
            "member's own: it is written on one's own membership only."
        ),
        request=MemberUpdateSerializer,
        responses=ConversationMemberSerializer,
    )
    @transaction.atomic
    def patch(self, request, conversation_uuid, user_id):
        body = MemberUpdateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        changes = body.validated_data
        if "role" in changes:
            self._require_group_admin()
        member = self._member(user_id)
        if "notification_level" in changes:
            if member.user_id != request.user.id:
                raise PermissionDenied(
                    _("A notification level is set on one's own membership.")
                )
            member.notification_level = changes["notification_level"]
            member.save(update_fields=["notification_level"])
        if "role" in changes and not set_member_role(
            member, changes["role"], by=request.user
        ):
            raise Conflict(_("A group needs at least one admin."))
        return Response(self.get_serializer(self._member(user_id)).data)

    @extend_schema(
        summary="Leave a conversation, or remove someone from a group",
        description=(
            "Anyone removes themself. Removing someone else is for group admins."
        ),
        responses={204: None},
    )
    @transaction.atomic
    def delete(self, request, conversation_uuid, user_id):
        leaving = user_id == request.user.id
        if not leaving:
            self._require_group_admin()
        if is_group_linked(conversation_uuid):
            raise PermissionDenied(FOLLOWS_ITS_GROUPS)
        end_membership(self._member(user_id), by=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Conversations"])
class ConversationReadView(ConversationMixin, APIView):
    @extend_schema(
        summary="Mark a conversation as read", request=None, responses={204: None}
    )
    def post(self, request, uuid):
        mark_conversation_read(self.membership)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Conversations"])
class MarkAllReadView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Mark every conversation as read",
        description=(
            "What marking each conversation read does, for all of the "
            "caller's conversations: their unread counts, the unread replies "
            "of their threads and their notifications."
        ),
        request=None,
        responses={204: None},
    )
    def post(self, request):
        mark_all_conversations_read(request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Conversations"])
class TypingIndicatorView(ConversationMixin, APIView):
    @extend_schema(
        summary="Tell the others one is typing", request=None, responses={204: None}
    )
    def post(self, request, uuid):
        started_typing(uuid, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Conversations"])
class UnreadCountsView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        summary="Count the caller's unread messages",
        responses={200: UNREAD_COUNTS_SCHEMA},
    )
    def get(self, request):
        return Response(get_unread_counts(request.user))


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    put=extend_schema(summary="Pin a conversation, for oneself"),
    delete=extend_schema(summary="Unpin a conversation"),
)
class ConversationPinView(ConversationMixin, LinkView):
    queryset = Conversation.objects.none()

    def get_object(self):
        return self.conversation_uuid

    def perform_link(self, conversation_uuid, data):
        pins.pin_conversation(self.request.user, conversation_uuid)

    def perform_unlink(self, conversation_uuid):
        pins.unpin_conversation(self.request.user, conversation_uuid)


@extend_schema(tags=["Chat - Conversations"])
@extend_schema_view(
    post=extend_schema(
        summary="Reorder the caller's pinned conversations",
        description="Every pinned conversation, in the order to keep them.",
    )
)
class ConversationReorderView(ReorderView):
    permission_classes = [IsAuthenticated]
    queryset = Conversation.objects.none()

    def get_queryset(self):
        return pins.pinned_conversations(self.request.user)

    def perform_reorder(self, conversations, data):
        if len(conversations) != self.get_queryset().count():
            raise ValidationError(
                {"uuids": [_("Name every pinned conversation, in the order to keep.")]}
            )
        pins.reorder_pinned_conversations(self.request.user, conversations)


@extend_schema(tags=["Chat - Conversations"])
class CancelReplyView(ConversationMixin, APIView):
    @extend_schema(
        summary="Stop the answer the assistant is writing",
        request=None,
        responses={204: None},
    )
    def post(self, request, uuid):
        if not bot_replies.cancel_reply(uuid):
            raise Conflict(_("No reply is being written."))
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Conversations"])
class RegenerateTitleView(ConversationMixin, APIView):
    @extend_schema(
        summary="Have the assistant name the conversation again",
        description="The new title reaches the pages through the stream.",
        request=None,
        responses={202: None},
    )
    def post(self, request, uuid):
        from workspace.ai.tasks.chat import generate_conversation_title

        if not is_bot_conversation(uuid):
            raise wrong_kind(_("Only AI conversations support title regeneration."))
        has_messages = Message.objects.filter(
            conversation_id=uuid, deleted_at__isnull=True
        ).exists()
        if not has_messages:
            raise Conflict(_("The conversation has no messages yet."))
        generate_conversation_title.apply_async(
            [str(uuid)], {"force": True}, priority=INTERACTIVE_PRIORITY
        )
        return Response(status=status.HTTP_202_ACCEPTED)
