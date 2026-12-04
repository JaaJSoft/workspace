from types import SimpleNamespace

from django.db import transaction
from django.http import Http404
from django.utils import timezone
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import ListCreateAPIView, RetrieveUpdateDestroyAPIView
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict
from workspace.common.mixins import CacheControlMixin
from workspace.common.serializers import unreachable
from workspace.common.views import LinkView
from workspace.core.events import emit

from ..events import (
    ConversationCleared,
    InteractionUpdated,
    MessageDeleted,
    MessageUpdated,
)
from ..filters import MessageFilter
from ..models import Conversation, ConversationMember, Message, MessageInteraction
from ..serializers import (
    InteractionAnswerSerializer,
    MessageCreateSerializer,
    MessageEditSerializer,
    MessageSerializer,
    ReaderSerializer,
    with_message_relations,
)
from ..services import bot_replies, pins
from ..services.conversations import can_clear_conversation
from ..services.deletion import clear_conversation, remove_message, soft_delete_message
from ..services.editing import edit_message
from ..services.posting import post_message
from ..services.reactions import remove_reaction, set_reaction
from ..services.reading import read_thread
from ..services.rendering import render_message_body
from ..services.sending import MessageRefused, send_message
from .context import ConversationMixin, MessageMixin, wrong_kind

# What a reaction is made of: the column it is stored in holds 32 characters.
EMOJI = serializers.CharField(max_length=32)


def _serialized(message_pk):
    return with_message_relations(Message.objects.filter(pk=message_pk)).get()


@extend_schema(tags=["Chat - Messages"])
@extend_schema_view(
    get=extend_schema(
        summary="List the messages of a conversation",
        description=(
            "Newest first. Thread replies are part of the list, each carrying "
            "its `thread_root`, and so is what is left of a deleted message."
        ),
    ),
    post=extend_schema(
        summary="Send a message",
        description=(
            "JSON, or multipart to upload files with it: the bytes go in the "
            "`file` field, repeated for several."
        ),
        request=MessageCreateSerializer,
        responses={201: MessageSerializer},
    ),
    delete=extend_schema(
        summary="Clear a conversation",
        description=(
            "Deletes every message for good. Only in a private conversation "
            "with an assistant."
        ),
        responses={204: None},
    ),
)
class MessageListView(CacheControlMixin, ConversationMixin, ListCreateAPIView):
    queryset = Message.objects.none()
    serializer_class = MessageSerializer
    filterset_class = MessageFilter
    parser_classes = [MultiPartParser, JSONParser]

    def get_queryset(self):
        return with_message_relations(
            Message.objects.filter(conversation_id=self.conversation_uuid)
        ).order_by("-created_at", "-uuid")

    def create(self, request, *args, **kwargs):
        from workspace.files.queries import resolve_accessible_files

        body = MessageCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data

        picked_files = resolve_accessible_files(request.user, data["files"])
        if picked_files is None:
            raise ValidationError(
                {"files": [_("One or more files not found or not accessible.")]}
            )
        reply_to = None
        if data["reply_to"]:
            reply_to = Message.objects.filter(
                pk=data["reply_to"],
                conversation_id=self.conversation_uuid,
                deleted_at__isnull=True,
            ).first()
            if reply_to is None:
                raise unreachable("reply_to")
        try:
            message = send_message(
                Conversation.objects.get(pk=self.conversation_uuid),
                request.user,
                data["body"],
                reply_to=reply_to,
                uploads=request.FILES.getlist("file"),
                picked_files=picked_files,
                duration=data["duration"],
            )
        except MessageRefused as refusal:
            raise ValidationError({refusal.field: [refusal.reason]}) from None
        return Response(
            self.get_serializer(_serialized(message.pk)).data,
            status=status.HTTP_201_CREATED,
        )

    def delete(self, request, *args, **kwargs):
        if not can_clear_conversation(request.user, self.conversation_uuid):
            raise PermissionDenied(
                _("Only a private conversation with an AI can be cleared.")
            )
        clear_conversation(self.conversation_uuid)
        emit(
            ConversationCleared,
            Conversation(pk=self.conversation_uuid),
            actor=request.user,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Messages"])
@extend_schema_view(
    get=extend_schema(summary="Get a message"),
    patch=extend_schema(
        summary="Edit a message",
        description="Its author only.",
        request=MessageEditSerializer,
        responses=MessageSerializer,
    ),
    delete=extend_schema(
        summary="Delete a message",
        description=(
            "Its author, or anyone for a message of an assistant. The message "
            "stays in the list, emptied, with its `deleted_at`."
        ),
    ),
)
class MessageDetailView(MessageMixin, RetrieveUpdateDestroyAPIView):
    queryset = Message.objects.none()
    serializer_class = MessageSerializer
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_object(self):
        return _serialized(self.message.pk)

    def _written_message(self):
        """The message, refused when it is a line the conversation keeps of
        what happened to it: nobody wrote it, its author included."""
        message = self.live_message()
        if message.kind == Message.Kind.SYSTEM:
            raise wrong_kind(_("A system message cannot be changed."))
        return message

    def update(self, request, *args, **kwargs):
        message = self._written_message()
        if message.author_id != request.user.id:
            raise PermissionDenied(_("Only the author can edit this message."))
        body = MessageEditSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        # False when the message was deleted while the request ran.
        if not edit_message(message, body.validated_data["body"]):
            raise Http404
        emit(MessageUpdated, message, actor=request.user)
        return Response(self.get_serializer(self.get_object()).data)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        # A second delete answers 404: running the unread accounting twice
        # would corrupt the counts.
        message = self._written_message()
        is_author = message.author_id == request.user.id
        if not is_author and not hasattr(message.author, "bot_profile"):
            raise PermissionDenied(_("Only the author can delete this message."))
        if not soft_delete_message(message):
            raise Http404
        emit(MessageDeleted, message, actor=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Messages"])
class MessageReadersView(MessageMixin, APIView):
    @extend_schema(
        summary="List who a message was sent to, and who read it",
        description="Every member but its author; `read_at` is null while unread.",
        responses=ReaderSerializer(many=True),
    )
    def get(self, request, uuid):
        message = self.live_message()
        members = (
            ConversationMember.objects.filter(
                conversation_id=message.conversation_id, left_at__isnull=True
            )
            .exclude(user_id=message.author_id)
            .select_related("user")
            .order_by("user__username", "pk")
        )
        rows = [
            {
                "user": member.user,
                "read_at": member.last_read_at
                if member.last_read_at and member.last_read_at >= message.created_at
                else None,
            }
            for member in members
        ]
        return Response(ReaderSerializer(rows, many=True).data)


@extend_schema(tags=["Chat - Messages"])
@extend_schema_view(
    put=extend_schema(summary="React to a message with an emoji"),
    delete=extend_schema(summary="Take one's reaction off a message"),
)
class ReactionView(MessageMixin, LinkView):
    queryset = Message.objects.none()

    def get_object(self):
        # What is stored is what was checked, not the path segment as sent.
        try:
            self.emoji = EMOJI.run_validation(self.kwargs["emoji"])
        except ValidationError as refusal:
            raise ValidationError({"emoji": refusal.detail}) from None
        return self.live_message()

    def perform_link(self, message, data):
        # False when the message was deleted while the request ran.
        if not set_reaction(message, self.request.user, self.emoji):
            raise Http404

    def perform_unlink(self, message):
        remove_reaction(message, self.request.user, self.emoji)


@extend_schema(tags=["Chat - Messages"])
@extend_schema_view(
    put=extend_schema(summary="Pin a message for the whole conversation"),
    delete=extend_schema(summary="Unpin a message"),
)
class MessagePinView(MessageMixin, LinkView):
    queryset = Message.objects.none()

    def get_object(self):
        return self.message

    def perform_link(self, message, data):
        if not pins.pin_message(self.live_message(), self.request.user):
            raise Http404

    def perform_unlink(self, message):
        pins.unpin_message(message, self.request.user)


@extend_schema(tags=["Chat - Messages"])
class MessageAnswerView(MessageMixin, APIView):
    @extend_schema(
        summary="Answer an assistant's question with one of its options",
        description=(
            "Posts the option as a message and answers it with 201; 200 when "
            "the same person repeats the same choice."
        ),
        request=InteractionAnswerSerializer,
        responses={201: MessageSerializer, 200: MessageSerializer},
    )
    def post(self, request, uuid):
        body = InteractionAnswerSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        option_index = body.validated_data["option_index"]

        interaction = MessageInteraction.objects.filter(
            message=self.message, kind=MessageInteraction.Kind.QUESTION
        ).first()
        if interaction is None:
            raise Http404
        options = (interaction.payload or {}).get("options", [])
        if option_index >= len(options):
            raise ValidationError(
                {"option_index": [_("The question has no such option.")]}
            )

        with transaction.atomic():
            locked = MessageInteraction.objects.select_for_update().get(
                pk=interaction.pk
            )
            if locked.interacted_at is not None:
                same_user = locked.interacted_by_id == request.user.id
                same_choice = (locked.state or {}).get("selected_index") == option_index
                if not (same_user and same_choice):
                    raise Conflict(_("The question was already answered."))
                answer = _serialized(locked.state["answer_message_id"])
                return Response(MessageSerializer(answer).data)
            answer = post_message(
                self.message.conversation,
                request.user,
                options[option_index],
                body_html=render_message_body(options[option_index]),
                reply_to=self.message,
            )
            locked.interacted_at = timezone.now()
            locked.interacted_by = request.user
            locked.state = {
                "selected_index": option_index,
                "answer_message_id": str(answer.uuid),
            }
            locked.save(update_fields=["interacted_at", "interacted_by", "state"])
            emit(InteractionUpdated, locked, actor=request.user)

        bot_replies.trigger_bot_response(
            self.message.conversation_id, answer, request.user
        )
        return Response(
            MessageSerializer(_serialized(answer.pk)).data,
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Chat - Messages"])
class MessageRetryView(MessageMixin, APIView):
    @extend_schema(
        summary="Have the assistant answer again",
        description=(
            "Removes the assistant's message and asks it for a new answer to "
            "the caller's last message."
        ),
        request=None,
        responses={204: None},
    )
    def post(self, request, uuid):
        target = self.message
        if not hasattr(target.author, "bot_profile"):
            raise wrong_kind(_("Only bot messages can be retried."))
        last_own = (
            Message.objects.filter(
                conversation_id=target.conversation_id,
                author=request.user,
                deleted_at__isnull=True,
            )
            .order_by("-created_at")
            .first()
        )
        if last_own is None:
            raise Conflict(_("No user message found to retry."))
        # Deleting empties the instance: the event is told from what named it.
        removed = SimpleNamespace(
            uuid=target.pk, conversation_id=target.conversation_id
        )
        remove_message(target)
        emit(MessageDeleted, removed, actor=request.user)
        bot_replies.trigger_bot_response(target.conversation_id, last_own, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Chat - Messages"])
class ThreadReadView(MessageMixin, APIView):
    @extend_schema(
        summary="Mark a thread as read",
        description="The thread is named by the message it hangs from.",
        request=None,
        responses={204: None},
    )
    def post(self, request, uuid):
        if self.message.thread_root_id is not None:
            raise Http404
        read_thread(self.message, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)
