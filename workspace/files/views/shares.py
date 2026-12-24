"""Who a file is shared with, and the public links that open it.

A share and a link are each a resource: listed and created under the file,
changed and removed at their own address. Sharing is the file's `share`
action, so only who manages the file gets past a 403, save for the share that
names the caller: it is theirs to give up.
"""

from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListCreateAPIView,
    RetrieveDestroyAPIView,
)
from rest_framework.response import Response
from rest_framework.views import APIView

from ..actions import ActionRegistry
from ..models import File, FileShare, FileShareLink
from ..queries import FilePermission, owned_files_qs, owned_share_links
from ..serializers import (
    FileShareSerializer,
    ShareLinkCreateSerializer,
    ShareLinkSerializer,
)
from ..services.share_notifications import notify_share_targets
from ..services.sharing import (
    create_share_link,
    leave_share,
    revoke_share_link,
    share_file,
    unshare_file,
)
from .context import NodeMixin, reachable_node


def _may_share(user, node, permission):
    return ActionRegistry.is_action_available(
        "share", user, node, permission=permission
    )


def _require_sharing(user, node, permission):
    """Sharing with someone is for files: the `share` action also covers
    folders, for their public links."""
    if node.node_type != File.NodeType.FILE:
        raise ValidationError({"detail": _("Only files can be shared.")})
    if not _may_share(user, node, permission):
        raise PermissionDenied()


def _targets(share):
    return {
        "target_user": share.shared_with,
        "target_group": share.shared_with_group,
        "target_project": share.shared_with_project,
    }


def _shares(file_obj):
    return (
        FileShare.objects.filter(file=file_obj)
        .select_related("shared_with", "shared_with_group", "shared_with_project")
        .order_by("created_at", "pk")
    )


@extend_schema(tags=["Files - Sharing"])
@extend_schema_view(
    get=extend_schema(
        summary="List who a file is shared with",
        description="The users, groups and projects, oldest share first.",
    ),
    post=extend_schema(
        summary="Share a file",
        description=(
            "With one of `user`, `group` and `project`: a group the caller "
            "may name, a project they can open. Those it reaches are told."
        ),
    ),
)
class FileShareListView(NodeMixin, ListCreateAPIView):
    queryset = FileShare.objects.none()
    serializer_class = FileShareSerializer
    pagination_class = None
    node_kwarg = "file_uuid"
    needs = {"GET": FilePermission.EDIT}

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        # Before the body is read: its refusals name who the file is shared with.
        if request.method == "POST":
            _require_sharing(request.user, self.node, self.permission)

    def get_queryset(self):
        return _shares(self.node)

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "file": getattr(self, "node", None)}

    def perform_create(self, serializer):
        user = self.request.user
        file_obj = self.node
        data = serializer.validated_data
        targets = {
            "target_user": data.get("shared_with"),
            "target_group": data.get("shared_with_group"),
            "target_project": data.get("shared_with_project"),
        }
        share, created, _changed = share_file(
            file_obj,
            permission=data.get("permission", FileShare.Permission.READ_ONLY),
            acting_user=user,
            **targets,
        )
        if created:
            notify_share_targets(
                file_obj,
                actor=user,
                title=lambda: (
                    _('%(actor)s shared "%(name)s" with you')
                    % {"actor": user.username, "name": file_obj.name}
                ),
                **targets,
            )
        serializer.instance = share


@extend_schema(tags=["Files - Sharing"])
class FileShareDetailView(GenericAPIView):
    queryset = FileShare.objects.none()
    serializer_class = FileShareSerializer
    lookup_field = "uuid"

    def get_object(self):
        """A share the caller manages, or the one that names them.

        Any other is a 404, like one that does not exist: who else the file
        is shared with is not theirs to know.
        """
        share = (
            FileShare.objects.filter(pk=self.kwargs["uuid"])
            .select_related(
                "file", "shared_with", "shared_with_group", "shared_with_project"
            )
            .first()
        )
        if share is None:
            raise NotFound()
        user = self.request.user
        self.node, self.permission = reachable_node(user, share.file_id)
        if share.shared_with_id != user.pk and not _may_share(
            user, self.node, self.permission
        ):
            raise NotFound()
        return share

    @extend_schema(
        summary="Change what a share allows",
        description="`permission` alone: who it is shared with does not change.",
    )
    def patch(self, request, uuid):
        share = self.get_object()
        _require_sharing(request.user, self.node, self.permission)
        serializer = self.get_serializer(share, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        permission = serializer.validated_data.get("permission", share.permission)
        share, _created, changed = share_file(
            share.file,
            permission=permission,
            acting_user=request.user,
            **_targets(share),
        )
        if changed:

            def title():
                if permission == FileShare.Permission.READ_WRITE:
                    message = _('Permission updated to read & write on "%(name)s"')
                else:
                    message = _('Permission updated to read only on "%(name)s"')
                return message % {"name": share.file.name}

            notify_share_targets(
                share.file, actor=request.user, title=title, **_targets(share)
            )
        return Response(self.get_serializer(share).data)

    @extend_schema(
        summary="Stop sharing a file with someone",
        description=(
            "Those who lose it are told. The person a share names may remove "
            "it too, without managing the file."
        ),
        responses={204: None},
    )
    def delete(self, request, uuid):
        share = self.get_object()
        if share.shared_with_id == request.user.pk and leave_share(
            self.node, user=request.user
        ):
            return Response(status=status.HTTP_204_NO_CONTENT)
        _require_sharing(request.user, self.node, self.permission)
        file_obj = share.file
        targets = _targets(share)
        unshare_file(file_obj, acting_user=request.user, **targets)
        notify_share_targets(
            file_obj,
            actor=request.user,
            title=lambda: (
                _('%(actor)s revoked your access to "%(name)s"')
                % {"actor": request.user.username, "name": file_obj.name}
            ),
            url="",
            **targets,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Files - Sharing"])
class FileLeaveView(NodeMixin, APIView):
    @extend_schema(
        summary="Leave a file shared with the caller",
        description=(
            "Give up the share that names the caller. The file, and its other "
            "shares, stay as they are. A file that reaches the caller through "
            "a group or a project follows their membership: 403."
        ),
        request=None,
        responses={204: None},
    )
    def post(self, request, uuid):
        if not leave_share(self.node, user=request.user):
            raise PermissionDenied()
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- public links ------------------------------------------------------------------


@extend_schema(tags=["Files - Sharing"])
@extend_schema_view(
    get=extend_schema(summary="List the public links of a file or a folder"),
    post=extend_schema(
        summary="Create a public link",
        description=(
            "To a file or a folder the caller owns. `mode` says whether it "
            "reads, takes files, or both."
        ),
        request=ShareLinkCreateSerializer,
        responses={201: ShareLinkSerializer},
    ),
)
class ShareLinkListView(NodeMixin, ListCreateAPIView):
    queryset = FileShareLink.objects.none()
    serializer_class = ShareLinkSerializer
    pagination_class = None
    node_kwarg = "file_uuid"

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        # A link is its owner's alone: not another member's of the group,
        # nor someone's the node is shared with.
        if not owned_files_qs(request.user).filter(pk=self.node.pk).exists():
            raise PermissionDenied()

    def get_queryset(self):
        return (
            FileShareLink.objects.filter(file=self.node)
            .select_related("file")
            .order_by("created_at", "pk")
        )

    def create(self, request, *args, **kwargs):
        options = ShareLinkCreateSerializer(data=request.data)
        options.is_valid(raise_exception=True)
        link = create_share_link(
            self.node, acting_user=request.user, **options.validated_data
        )
        return Response(self.get_serializer(link).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=["Files - Sharing"])
@extend_schema_view(
    get=extend_schema(summary="Get a public link"),
    delete=extend_schema(
        summary="Revoke a public link",
        description="Whoever holds its address stops reaching the file at once.",
    ),
)
class ShareLinkDetailView(RetrieveDestroyAPIView):
    queryset = FileShareLink.objects.none()
    serializer_class = ShareLinkSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return owned_share_links(self.request.user).select_related("file")

    def perform_destroy(self, link):
        revoke_share_link(link.file, link_uuid=link.pk, acting_user=self.request.user)
