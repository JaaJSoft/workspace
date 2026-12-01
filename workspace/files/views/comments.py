"""The comments of a file or a folder, open to everyone who can open it."""

from django.utils import timezone
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.generics import GenericAPIView, ListAPIView, ListCreateAPIView
from rest_framework.response import Response

from workspace.notifications.services.notifications import mark_source_read
from workspace.users.serializers import UserSummarySerializer

from ..models import FileComment
from ..serializers import FileCommentSerializer
from ..services.comments import (
    mentionable_users,
    notify_comment_added,
    notify_comment_edited,
)
from .context import NodeMixin, reachable_node


def _mentions(audience):
    return {"mention_map": {user.username: user.pk for user in audience}}


@extend_schema(tags=["Files - Comments"])
@extend_schema_view(
    get=extend_schema(
        summary="List the users who can be mentioned on a file",
        description="Everyone who can see it: its owner, its group, who it is shared with.",
    )
)
class MentionableUsersView(NodeMixin, ListAPIView):
    queryset = FileComment.objects.none()
    serializer_class = UserSummarySerializer
    pagination_class = None
    filter_backends = []

    def get_queryset(self):
        return mentionable_users(self.node)


@extend_schema(tags=["Files - Comments"])
@extend_schema_view(
    get=extend_schema(
        summary="List the comments of a file",
        description="Oldest first. Reading them marks what the caller was told of them as read.",
    ),
    post=extend_schema(
        summary="Comment a file",
        description="Who can be mentioned is at `/files/{uuid}/mentionable-users`.",
    ),
)
class FileCommentListView(NodeMixin, ListCreateAPIView):
    queryset = FileComment.objects.none()
    serializer_class = FileCommentSerializer
    node_kwarg = "file_uuid"

    def get_queryset(self):
        return (
            FileComment.objects.filter(file=self.node, deleted_at__isnull=True)
            .select_related("author")
            .order_by("created_at", "pk")
        )

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if hasattr(self, "node"):
            self.audience = mentionable_users(self.node)
            context.update(_mentions(self.audience))
        return context

    def list(self, request, *args, **kwargs):
        mark_source_read(request.user, self.node)
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        comment = serializer.save(file=self.node, author=self.request.user)
        notify_comment_added(
            self.node, self.request.user, comment.body, audience=self.audience
        )


@extend_schema(tags=["Files - Comments"])
class FileCommentDetailView(GenericAPIView):
    queryset = FileComment.objects.none()
    serializer_class = FileCommentSerializer
    lookup_field = "uuid"

    def get_object(self):
        """The caller's own comment, on a node they can still open."""
        comment = (
            FileComment.objects.filter(pk=self.kwargs["uuid"], deleted_at__isnull=True)
            .select_related("author", "file")
            .first()
        )
        if comment is None:
            raise NotFound()
        reachable_node(self.request.user, comment.file_id)
        if comment.author_id != self.request.user.pk:
            raise PermissionDenied()
        return comment

    @extend_schema(summary="Edit a comment", description="Its author alone.")
    def patch(self, request, uuid):
        comment = self.get_object()
        audience = mentionable_users(comment.file)
        serializer = self.get_serializer(
            comment,
            data=request.data,
            partial=True,
            context={**self.get_serializer_context(), **_mentions(audience)},
        )
        serializer.is_valid(raise_exception=True)
        old_body = comment.body
        if "body" in serializer.validated_data:
            comment.body = serializer.validated_data["body"]
            comment.edited_at = timezone.now()
            comment.save(update_fields=["body", "edited_at"])
            notify_comment_edited(
                comment.file, request.user, old_body, comment.body, audience=audience
            )
        return Response(serializer.data)

    @extend_schema(
        summary="Delete a comment",
        description="Its author alone.",
        responses={204: None},
    )
    def delete(self, request, uuid):
        comment = self.get_object()
        comment.deleted_at = timezone.now()
        comment.save(update_fields=["deleted_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)
