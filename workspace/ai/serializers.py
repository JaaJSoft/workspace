import mistune
from django.urls import reverse
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.serializers import (
    ApiModelSerializer,
    InstantField,
    SummaryField,
    unreachable,
)
from workspace.users.serializers import UserSummarySerializer

from .models import AITask, UserMemory
from .services.task_requests import STARTABLE_TYPES

# escape=True so raw HTML in LLM output is escaped instead of executed when the
# rendered string is injected via Alpine x-html. mistune.html() uses escape=False.
_md = mistune.create_markdown(
    escape=True,
    plugins=["strikethrough", "footnotes", "table", "speedup"],
)


class BotSerializer(UserSummarySerializer):
    """An assistant: its account, as every user is shown, and its profile."""

    description = serializers.CharField(source="bot_profile.description")
    created_at = InstantField(source="bot_profile.created_at")


class AITaskSerializer(ApiModelSerializer):
    type = serializers.ChoiceField(
        source="task_type", choices=AITask.TaskType.choices, read_only=True
    )
    progress = serializers.SerializerMethodField(
        help_text=(
            "A generation cannot be measured: null until the task is "
            "completed, 1 from then on."
        )
    )
    content_url = serializers.SerializerMethodField(
        help_text="The picture an image edit drew, once completed; null otherwise."
    )
    result_html = serializers.SerializerMethodField(
        help_text="The result rendered from Markdown, for the types whose result is prose."
    )

    class Meta:
        model = AITask
        fields = [
            "uuid",
            "type",
            "status",
            "progress",
            "error",
            "result",
            "result_html",
            "content_url",
            "model_used",
            "prompt_tokens",
            "completion_tokens",
            "generation_seconds",
            "answer_tokens",
            "answer_seconds",
            "created_at",
            "completed_at",
        ]
        read_only_fields = fields

    @extend_schema_field(
        serializers.FloatField(min_value=0, max_value=1, allow_null=True)
    )
    def get_progress(self, obj):
        return 1.0 if obj.status == AITask.Status.COMPLETED else None

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_content_url(self, obj):
        if (
            obj.task_type != AITask.TaskType.IMAGE_EDIT
            or obj.status != AITask.Status.COMPLETED
        ):
            return None
        return reverse("ai-task-content", args=[obj.pk])

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_result_html(self, obj):
        if obj.status != AITask.Status.COMPLETED or not obj.result:
            return None
        if obj.task_type == AITask.TaskType.SUMMARIZE:
            return _md(obj.result)
        if obj.task_type == AITask.TaskType.EDITOR and obj.input_data.get("action") in (
            "explain",
            "summarize",
        ):
            return _md(obj.result)
        return None


def _own_row(queryset, pk):
    """The row *pk* names among *queryset*, the ones the caller can reach.
    One out of reach is refused with the words an unknown one gets."""
    row = queryset.filter(pk=pk).first()
    if row is None:
        raise unreachable()
    return row


class TaskRequestSerializer(serializers.Serializer):
    """What starts a task: its type, and the fields that type works from."""

    type = serializers.ChoiceField(choices=STARTABLE_TYPES)

    def _own_message(self, pk):
        from workspace.mail.queries import user_messages

        # Retired rows included: a move or a sync retires the row of a message
        # the caller may still have open, and the worker reads it all the same.
        return _own_row(user_messages(self.context["request"].user), pk)

    def _own_account(self, pk):
        from workspace.mail.queries import user_accounts

        return _own_row(user_accounts(self.context["request"].user), pk)


class SummarizeRequestSerializer(TaskRequestSerializer):
    message = serializers.UUIDField(help_text="The mail message to summarize.")

    def validate_message(self, value):
        return self._own_message(value)


class ReplyRequestSerializer(TaskRequestSerializer):
    message = serializers.UUIDField(help_text="The mail message to reply to.")
    instructions = serializers.CharField(help_text="What the reply should say.")

    def validate_message(self, value):
        return self._own_message(value)


class ComposeRequestSerializer(TaskRequestSerializer):
    instructions = serializers.CharField(help_text="What the email should say.")
    context = serializers.CharField(
        required=False, allow_blank=True, default="", help_text="Optional context."
    )
    account = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text="The mail account whose tone to match.",
    )

    def validate_account(self, value):
        return None if value is None else self._own_account(value)


class ClassifyRequestSerializer(TaskRequestSerializer):
    account = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text="The mail account to sort; every account without it.",
    )
    folder = serializers.UUIDField(
        required=False,
        allow_null=True,
        default=None,
        help_text="The folder to sort; the inbox without it.",
    )

    def validate_account(self, value):
        return None if value is None else self._own_account(value)

    def validate(self, attrs):
        from workspace.mail.queries import user_folders

        if attrs.get("folder") is not None:
            folders = user_folders(self.context["request"].user)
            if attrs.get("account") is not None:
                folders = folders.filter(account=attrs["account"])
            try:
                attrs["folder"] = _own_row(folders, attrs["folder"])
            except serializers.ValidationError as error:
                raise serializers.ValidationError({"folder": error.detail}) from None
        return attrs


class EditorRequestSerializer(TaskRequestSerializer):
    ACTION_CHOICES = [
        ("improve", "Improve"),
        ("explain", "Explain"),
        ("summarize", "Summarize"),
        ("custom", "Custom"),
    ]

    action = serializers.ChoiceField(
        choices=ACTION_CHOICES, help_text="What to do with the content."
    )
    content = serializers.CharField(help_text="The text or code to work on.")
    language = serializers.CharField(
        required=False, allow_blank=True, default="", help_text="Programming language."
    )
    filename = serializers.CharField(
        required=False, allow_blank=True, default="", help_text="Filename, for context."
    )
    instructions = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
        help_text="What to do, for the custom action.",
    )

    def validate(self, attrs):
        if attrs["action"] == "custom" and not attrs.get("instructions"):
            raise serializers.ValidationError(
                {"instructions": _("Instructions are required for custom actions.")}
            )
        return attrs


TASK_REQUESTS = {
    AITask.TaskType.SUMMARIZE: SummarizeRequestSerializer,
    AITask.TaskType.REPLY: ReplyRequestSerializer,
    AITask.TaskType.COMPOSE: ComposeRequestSerializer,
    AITask.TaskType.CLASSIFY: ClassifyRequestSerializer,
    AITask.TaskType.EDITOR: EditorRequestSerializer,
}


class UserMemorySerializer(ApiModelSerializer):
    bot = SummaryField(UserSummarySerializer, read_only=True)

    class Meta:
        model = UserMemory
        fields = ["uuid", "key", "content", "bot", "created_at", "updated_at"]
        read_only_fields = ["uuid", "created_at", "updated_at"]
        # The unique constraint spans user and bot, which a write never
        # names: validate_key checks it for the memory at hand.
        validators = []

    def validate_key(self, value):
        memory = self.instance
        taken = UserMemory.objects.filter(
            user_id=memory.user_id, bot_id=memory.bot_id, key=value
        ).exclude(pk=memory.pk)
        if taken.exists():
            raise serializers.ValidationError(
                _("Another memory of this assistant already has this key.")
            )
        return value
