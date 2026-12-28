from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.http import FileResponse
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import (
    PolymorphicProxySerializer,
    extend_schema,
    extend_schema_view,
)
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied, Throttled
from rest_framework.generics import (
    GenericAPIView,
    ListAPIView,
    ListCreateAPIView,
    RetrieveAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from workspace.common.exceptions import Unavailable
from workspace.common.views import taken_value_refused
from workspace.files.queries import reachable_among
from workspace.files.views.context import refuse_quarantined

from .filters import MemoryFilter, TaskFilter
from .models import AITask, UserMemory
from .queries import usable_bots, user_memories, user_tasks
from .serializers import (
    TASK_REQUESTS,
    AITaskSerializer,
    BotSerializer,
    TaskRequestSerializer,
    UserMemorySerializer,
)
from .services import task_requests
from .services.image_edit_blobs import result_name


class AIUnavailable(Unavailable):
    """The server has no AI provider: nothing a request can change."""

    default_detail = gettext_lazy("AI is not configured.")
    default_code = "ai_unavailable"


@extend_schema(tags=["AI"])
@extend_schema_view(
    get=extend_schema(summary="List the assistants the caller may talk to")
)
class BotListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    queryset = get_user_model().objects.none()
    serializer_class = BotSerializer
    # The assistants of an instance, listed whole.
    pagination_class = None

    def get_queryset(self):
        return usable_bots(self.request.user).order_by("username", "pk")


class TaskRowsMixin:
    """The tasks started for the caller."""

    permission_classes = [IsAuthenticated]
    queryset = AITask.objects.none()
    serializer_class = AITaskSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return user_tasks(self.request.user).order_by("-created_at", "-uuid")


@extend_schema(tags=["AI"])
@extend_schema_view(
    get=extend_schema(summary="List the caller's AI tasks, newest first"),
    post=extend_schema(
        summary="Start an AI task",
        description=(
            "`type` says what to do, and which other fields the body takes. "
            "Answers 202 with the task, to read again until its status is "
            "`completed` or `failed`. Refused with 503 on a server without "
            "AI, 403 when the caller switched this use of AI off, and 429 "
            "for a sorting of the mailbox asked again within five minutes."
        ),
        request=PolymorphicProxySerializer(
            component_name="AITaskRequest",
            serializers=[*TASK_REQUESTS.values()],
            resource_type_field_name="type",
        ),
        responses={202: AITaskSerializer},
    ),
)
class TaskListView(TaskRowsMixin, ListCreateAPIView):
    filterset_class = TaskFilter

    def create(self, request, *args, **kwargs):
        context = self.get_serializer_context()
        try:
            # Asked first: without AI, no body is worth checking.
            task_requests.check_allowed(request.user)
            named = TaskRequestSerializer(data=request.data, context=context)
            named.is_valid(raise_exception=True)
            task_type = named.validated_data["type"]
            task_requests.check_allowed(request.user, task_type)
            body = TASK_REQUESTS[task_type](data=request.data, context=context)
            body.is_valid(raise_exception=True)
            fields = dict(body.validated_data)
            fields.pop("type")
            task = task_requests.start_task(request.user, task_type, **fields)
        except task_requests.AIUnavailable as refusal:
            raise AIUnavailable(refusal.args[0]) from None
        except task_requests.FeatureDisabled as refusal:
            raise PermissionDenied(refusal.args[0]) from None
        except task_requests.TooSoon as refusal:
            raise Throttled(detail=refusal.args[0]) from None
        return Response(self.get_serializer(task).data, status=status.HTTP_202_ACCEPTED)


@extend_schema(tags=["AI"])
@extend_schema_view(get=extend_schema(summary="Get an AI task and its result"))
class TaskDetailView(TaskRowsMixin, RetrieveAPIView):
    pass


@extend_schema(tags=["AI"])
class TaskContentView(TaskRowsMixin, GenericAPIView):
    @extend_schema(
        summary="Get the picture an image edit drew",
        description=(
            "404 until the task is completed, and once it is purged. 403 with"
            " a `reason` while the file it was drawn from is quarantined."
        ),
        responses={
            (200, "image/png"): OpenApiTypes.BINARY,
            403: OpenApiTypes.OBJECT,
            404: OpenApiTypes.OBJECT,
        },
    )
    def get(self, request, uuid):
        task = self.get_object()
        if (
            task.task_type != AITask.TaskType.IMAGE_EDIT
            or task.status != AITask.Status.COMPLETED
        ):
            raise NotFound()
        # The picture is drawn from the file's: who may not read one may not
        # read the other.
        nodes = reachable_among(request.user, [task.input_data["file"]])
        if not nodes:
            raise NotFound()
        refuse_quarantined(nodes[0])
        try:
            picture = default_storage.open(result_name(task.pk), "rb")
        except OSError:
            raise NotFound() from None
        return FileResponse(picture, content_type="image/png")


class MemoryRowsMixin:
    """What the assistants remember about the caller."""

    permission_classes = [IsAuthenticated]
    queryset = UserMemory.objects.none()
    serializer_class = UserMemorySerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return (
            user_memories(self.request.user)
            .select_related("bot")
            .order_by("key", "uuid")
        )


@extend_schema(tags=["AI"])
@extend_schema_view(
    get=extend_schema(summary="List what the assistants remember about the caller")
)
class MemoryListView(MemoryRowsMixin, ListAPIView):
    filterset_class = MemoryFilter


@extend_schema(tags=["AI"])
@extend_schema_view(
    get=extend_schema(summary="Get a memory"),
    patch=extend_schema(summary="Correct a memory"),
    delete=extend_schema(summary="Make an assistant forget a memory"),
)
class MemoryDetailView(MemoryRowsMixin, RetrieveUpdateDestroyAPIView):
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def perform_update(self, serializer):
        memory = serializer.instance
        changed = {**serializer.validated_data, "updated_at": timezone.now()}
        # A conditional update: the assistant may have saved this key, or
        # forgotten this memory, since the request read it.
        with taken_value_refused(
            "key", gettext("Another memory of this assistant already has this key.")
        ):
            written = UserMemory.objects.filter(pk=memory.pk).update(**changed)
        if not written:
            # Forgotten meanwhile: the 404 a request sent now gets.
            self.get_object()
        for name, value in changed.items():
            setattr(memory, name, value)
