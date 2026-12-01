"""The caller's tags, and which of their files carry them.

Tags are personal: nobody sees someone else's, on a shared file either.
"""

from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListCreateAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.views import LinkView

from ..actions import ActionRegistry
from ..models import FileTag, Tag
from ..serializers import TagMergeSerializer, TagSerializer
from ..services.tags import (
    TagMergeError,
    merge_tags,
    purge_unused_tags,
    tags_with_usage,
)
from .context import NodeMixin


@extend_schema(tags=["Files - Tags"])
@extend_schema_view(
    get=extend_schema(
        summary="List tags", description="By name, each with `file_count`."
    ),
    post=extend_schema(summary="Create a tag"),
)
class TagListView(ListCreateAPIView):
    queryset = Tag.objects.none()
    serializer_class = TagSerializer
    pagination_class = None

    def get_queryset(self):
        return tags_with_usage(self.request.user)

    def perform_create(self, serializer):
        serializer.save(owner=self.request.user)


@extend_schema(tags=["Files - Tags"])
@extend_schema_view(
    get=extend_schema(summary="Get a tag"),
    patch=extend_schema(summary="Update a tag"),
    delete=extend_schema(
        summary="Delete a tag", description="The files that carried it stay."
    ),
)
class TagDetailView(RetrieveUpdateDestroyAPIView):
    queryset = Tag.objects.none()
    serializer_class = TagSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return tags_with_usage(self.request.user)


@extend_schema(tags=["Files - Tags"])
class TagMergeView(GenericAPIView):
    queryset = Tag.objects.none()
    serializer_class = TagMergeSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return tags_with_usage(self.request.user)

    @extend_schema(
        summary="Merge a tag into another one",
        description=(
            "Every file that carried it carries the other one, once, and "
            "this tag is deleted."
        ),
        responses={200: TagSerializer},
    )
    def post(self, request, uuid):
        source = self.get_object()
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        target = body.validated_data["into"]
        try:
            merge_tags(source, target)
        except TagMergeError:
            raise ValidationError(
                {"into": [_("A tag cannot be merged into itself.")]}
            ) from None
        merged = self.get_queryset().get(pk=target.pk)
        return Response(
            TagSerializer(merged, context=self.get_serializer_context()).data
        )


@extend_schema(tags=["Files - Tags"])
class TagPurgeView(APIView):
    @extend_schema(
        summary="Delete every tag no file carries",
        description="A tag of a trashed file is still carried.",
        request=None,
        responses={204: None},
    )
    def post(self, request):
        purge_unused_tags(request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Files - Tags"])
@extend_schema_view(
    put=extend_schema(summary="Put a tag on a file or a folder"),
    delete=extend_schema(
        operation_id="api_v1_files_file_tags_destroy",
        summary="Take a tag off a file or a folder",
    ),
)
class FileTagView(NodeMixin, LinkView):
    queryset = Tag.objects.none()
    lookup_field = "uuid"
    node_kwarg = "file_uuid"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not ActionRegistry.is_action_available(
            "manage_tags", request.user, self.node, permission=self.permission
        ):
            raise PermissionDenied(_("This item cannot be tagged."))

    def get_queryset(self):
        return Tag.objects.filter(owner=self.request.user)

    def perform_link(self, tag, data):
        FileTag.objects.get_or_create(file=self.node, tag=tag)

    def perform_unlink(self, tag):
        FileTag.objects.filter(file=self.node, tag=tag).delete()
