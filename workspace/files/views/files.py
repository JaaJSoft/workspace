"""Files and folders: the list, one node, the trash, and what acts on a
selection of them.

A node the caller cannot open answers like one that does not exist. Moving,
copying, restoring and purging go through ``/api/v1/files/operations``; the
bytes of a file are at its ``/content``.
"""

import json

from django.db.models.functions import Lower
from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListAPIView,
    ListCreateAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.response import Response

from workspace.common.serializers import UuidListSerializer
from workspace.common.views import BatchView

from ..actions import ActionRegistry
from ..filters import FileFilter, TrashFilter, listed_nodes
from ..models import File, FileTag
from ..queries import (
    FilePermission,
    accessible_files_q,
    annotate_for_serializer,
    get_permissions_bulk,
    reads_full_path,
    restorable_files_qs,
    shared_files_qs,
    trash_permissions_bulk,
)
from ..sensitivity import mark_sensitive, with_sensitivity
from ..serializers import (
    FILE_ACTIONS_SCHEMA,
    FileBatchActionsSerializer,
    FileBatchSelectionSerializer,
    FileContentStale,
    FileLocked,
    FileMarkingSerializer,
    FileSerializer,
    FileTaggingSerializer,
    ListingQuerySerializer,
    locked_payload,
)
from ..services.announcements import announce_replaced
from ..services.batch_actions import shared_actions
from ..services.content_hash import find_duplicates
from ..services.listing import queried_nodes
from ..services.locking import precondition_hash
from ..services.marks import set_favorite, set_pinned, with_marks
from ..services.refusals import Refusal, Refused
from ..services.scanning.policy import with_scan
from ..services.sharing import with_own_share
from ..services.shortcuts import attach_resolutions
from ..services.trash import trash_item
from .context import (
    NodeMixin,
    answered_node,
    answered_nodes,
    named_nodes,
    reachable_node,
)


@extend_schema(tags=["Files"])
@extend_schema_view(
    get=extend_schema(
        summary="List files and folders",
        description=(
            "Every live node the caller can open: their own, their groups' "
            "and what was shared with them. Folders and files apart, by name."
        ),
    ),
    post=extend_schema(
        summary="Create a file, a folder or a shortcut",
        description=(
            "A folder, a shortcut or an empty file as JSON; a file with its "
            "bytes as multipart/form-data, in `file`. Large files go through "
            "`/api/v1/files/uploads`. With `on_conflict` set to `replace`, a "
            "file of the same name takes the bytes and is answered with a 200."
        ),
        responses={
            200: OpenApiResponse(
                response=FileSerializer,
                description="The existing file, its content replaced.",
            ),
            201: FileSerializer,
        },
    ),
)
class FileListView(ListCreateAPIView):
    queryset = File.objects.none()
    serializer_class = FileSerializer
    filterset_class = FileFilter

    def get_queryset(self):
        nodes = annotate_for_serializer(listed_nodes(self.request), self.request.user)
        return nodes.order_by("node_type", Lower("name"), "pk")

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self.request.method == "POST":
            # Asked again inside the write, where the database can decide it.
            context["expected_content_hash"] = precondition_hash(self.request)
        return context

    def create(self, request, *args, **kwargs):
        # Dropped like any unknown field, they would leave an empty file
        # behind a 201 and their sender none the wiser.
        stray = [name for name in request.FILES if name != "file"]
        if stray:
            raise ValidationError(
                {name: [_("The bytes of a file go in `file`.")] for name in stray}
            )
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        node = serializer.save()
        replaced = getattr(serializer, "replaced_existing", False)
        if replaced:
            announce_replaced(node, request.user)
        body = self.get_serializer(answered_node(request.user, node.pk)).data
        return Response(
            body, status=status.HTTP_200_OK if replaced else status.HTTP_201_CREATED
        )


@extend_schema(tags=["Files"])
@extend_schema_view(
    get=extend_schema(summary="Get a file or a folder"),
    patch=extend_schema(
        summary="Update a file or a folder",
        description=(
            "Rename it, change a folder's icon or its color, or mark it sensitive. "
            "Needs edit rights. Its bytes are replaced with a `PUT` on its "
            "`/content`, and it moves through `/api/v1/files/operations`."
        ),
    ),
    delete=extend_schema(
        summary="Move a file or a folder to the trash",
        description=(
            "With what it holds. A selection goes through `/api/v1/files/operations`."
        ),
    ),
)
class FileDetailView(RetrieveUpdateDestroyAPIView):
    queryset = File.objects.none()
    serializer_class = FileSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_object(self):
        user = self.request.user
        node, self.permission = reachable_node(user, self.kwargs["uuid"])
        # Before the serializer, whose name check would tell a reader which
        # names are taken in a folder they cannot open.
        if self.request.method == "PATCH" and self.permission < FilePermission.EDIT:
            raise PermissionDenied()
        return answered_node(user, node.pk)

    def perform_update(self, serializer):
        user = self.request.user
        node = serializer.instance
        permission = self.permission
        if (
            "is_sensitive" in serializer.validated_data
            and not ActionRegistry.is_action_available(
                "toggle_sensitive", user, node, permission=permission
            )
        ):
            raise PermissionDenied(_("This file cannot be marked sensitive."))
        if {
            "icon",
            "color",
        } & serializer.validated_data.keys() and not ActionRegistry.is_action_available(
            "customize_icon", user, node, permission=permission
        ):
            raise PermissionDenied(_("Only a folder takes an icon and a color."))
        # The only check a write without content gets against a stale page.
        expected = precondition_hash(self.request)
        if expected is not None and node.content_hash != expected:
            raise FileContentStale(
                {
                    "detail": FileContentStale.default_detail,
                    "content_hash": node.content_hash,
                }
            )
        serializer.save()
        serializer.instance = answered_node(user, node.pk)

    def perform_destroy(self, instance):
        try:
            trash_item(self.request.user, instance)
        except Refused as refusal:
            if refusal.reason == Refusal.LOCKED:
                raise FileLocked(locked_payload(refusal.holder)) from refusal
            raise PermissionDenied(
                _("This item cannot be moved to the trash.")
            ) from refusal


@extend_schema(tags=["Files"])
@extend_schema_view(
    get=extend_schema(
        summary="List the trash",
        description=(
            "The trashed nodes the caller may restore: their own, and those "
            "of the groups they are in. Restoring, purging and emptying go "
            "through `/api/v1/files/operations`."
        ),
    )
)
class FileTrashView(ListAPIView):
    queryset = File.objects.none()
    serializer_class = FileSerializer
    filterset_class = TrashFilter

    def get_queryset(self):
        user = self.request.user
        trashed = restorable_files_qs(user).filter(deleted_at__isnull=False)
        return annotate_for_serializer(trashed, user).order_by(
            "node_type", Lower("name"), "pk"
        )


@extend_schema(tags=["Files"])
@extend_schema_view(
    get=extend_schema(
        summary="List the files holding the same content",
        description=(
            "The live files whose bytes are those of this one, in the same "
            "space: the owner's personal files, or the same group's."
        ),
    )
)
class FileDuplicatesView(NodeMixin, ListAPIView):
    queryset = File.objects.none()
    serializer_class = FileSerializer

    def get_queryset(self):
        user = self.request.user
        copies = find_duplicates(self.node)
        if not reads_full_path(self.permission):
            # Reached through a share: the same space holds files of the
            # owner the caller cannot open.
            copies = copies.filter(pk__in=shared_files_qs(user).values("pk"))
        return annotate_for_serializer(copies, user).order_by(Lower("name"), "pk")


@extend_schema(tags=["Files"])
class FileBatchView(BatchView):
    """One change on a selection of files and folders.

    `favorite` and `unfavorite`, `pin` and `unpin` (folders), `tag` and
    `untag` with the tag in `data`, and `edit` to mark files sensitive or not.
    Nothing changes when one of the rows refuses it.

    The selection is named one by one in `uuids`, or by `query`: a listing,
    whose every node is changed, and the answer is then a 204.
    """

    queryset = File.objects.none()
    serializer_class = FileSerializer
    batch_name = "File"
    batch_query = ListingQuerySerializer
    batch_actions = {
        "favorite": None,
        "unfavorite": None,
        "pin": None,
        "unpin": None,
        "tag": FileTaggingSerializer,
        "untag": FileTaggingSerializer,
        "edit": FileMarkingSerializer,
    }

    def get_rows(self, uuids):
        return named_nodes(self.request.user, uuids)

    def get_queried_rows(self, query):
        return list(queried_nodes(self.request, query))

    def _answer(self, rows):
        if self.by_query:
            return None
        found = answered_nodes(self.request.user, [row.pk for row in rows]).in_bulk()
        return [found[row.pk] for row in rows]

    def _require(self, action_id, rows, refusal):
        user = self.request.user
        permissions = get_permissions_bulk(user, rows)
        for row in rows:
            if not ActionRegistry.is_action_available(
                action_id, user, row, permission=permissions[row.pk]
            ):
                raise PermissionDenied(refusal)

    def _mark(self, mark, rows, value, refusal):
        done = mark(self.request.user, [row.pk for row in rows], value)
        if len(done) != len(rows):
            raise PermissionDenied(refusal)
        return self._answer(rows)

    def perform_favorite(self, rows, data):
        return self._mark(
            set_favorite, rows, True, _("One or more items cannot be marked.")
        )

    def perform_unfavorite(self, rows, data):
        return self._mark(
            set_favorite, rows, False, _("One or more items cannot be marked.")
        )

    def _require_folders(self, rows):
        if any(row.node_type != File.NodeType.FOLDER for row in rows):
            named = "query" if self.by_query else "uuids"
            raise ValidationError({named: [_("Only folders can be pinned.")]})

    def perform_pin(self, rows, data):
        self._require_folders(rows)
        return self._mark(
            set_pinned, rows, True, _("One or more folders cannot be pinned.")
        )

    def perform_unpin(self, rows, data):
        self._require_folders(rows)
        return self._mark(
            set_pinned, rows, False, _("One or more folders cannot be pinned.")
        )

    def perform_tag(self, rows, data):
        self._require("manage_tags", rows, _("One or more items cannot be tagged."))
        FileTag.objects.bulk_create(
            [FileTag(file=row, tag=data["tag"]) for row in rows], ignore_conflicts=True
        )
        return self._answer(rows)

    def perform_untag(self, rows, data):
        self._require("manage_tags", rows, _("One or more items cannot be tagged."))
        FileTag.objects.filter(file__in=rows, tag=data["tag"]).delete()
        return self._answer(rows)

    def perform_edit(self, rows, data):
        # The rule reads the level a file holds, which the rows named lack.
        levelled = with_sensitivity(
            File.objects.filter(pk__in=[row.pk for row in rows])
        )
        self._require(
            "toggle_sensitive",
            list(levelled),
            _("One or more files cannot be marked sensitive."),
        )
        mark_sensitive([row.pk for row in rows], data["is_sensitive"])
        return self._answer(rows)


@extend_schema(tags=["Files"])
class FileAvailableActionsView(GenericAPIView):
    """What the caller may do to files and folders, trashed ones included.

    A read, sent as a POST because the list of uuids can be long. A uuid the
    caller cannot reach comes back with no action, like one that does not
    exist.
    """

    serializer_class = UuidListSerializer

    @extend_schema(
        summary="Get the actions available on files and folders",
        responses={200: FILE_ACTIONS_SCHEMA},
    )
    def post(self, request):
        from workspace.notes.services.journal import journal_folder_id

        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        uuids = body.validated_data["uuids"]
        user = request.user
        reachable = File.objects.filter(accessible_files_q(user), pk__in=uuids)
        nodes = list(
            with_scan(
                with_own_share(with_marks(with_sensitivity(reachable), user), user)
            ).distinct()
        )
        permissions = trash_permissions_bulk(user, nodes)
        # What open_target reads: the shortcuts' targets, under the caller's
        # own permission on each.
        attach_resolutions(user, nodes)
        journal_folder = journal_folder_id(user)

        # The same dozen actions repeat for every file: a listing of 1,500
        # entries answered 2 MB of repeated objects before the catalogue.
        catalogue = {}
        keys_by_payload = {}
        files = {str(uuid): [] for uuid in uuids}
        for node in nodes:
            keys = files[str(node.pk)]
            for data in ActionRegistry.get_available_actions(
                user,
                node,
                permission=permissions[node.pk],
                journal_folder=journal_folder,
            ):
                payload = json.dumps(data, sort_keys=True)
                key = keys_by_payload.get(payload)
                if key is None:
                    key = data["id"]
                    variant = 1
                    while key in catalogue:
                        variant += 1
                        key = f"{data['id']}#{variant}"
                    catalogue[key] = data
                    keys_by_payload[payload] = key
                keys.append(key)
        return Response({"actions": catalogue, "files": files})


@extend_schema(tags=["Files"])
class FileBatchAvailableActionsView(GenericAPIView):
    """What a batch may do to a selection of files and folders.

    The selection is named one by one in `uuids`, or by `query`: a listing,
    read when the request is served. A read, sent as a POST for the same
    reason as the actions of each node. A uuid the caller cannot reach leaves
    the selection no action, like one that does not exist.
    """

    serializer_class = FileBatchSelectionSerializer

    @extend_schema(
        summary="Get the actions a batch may take on a selection",
        responses={200: FileBatchActionsSerializer},
    )
    def post(self, request):
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        user = request.user
        if "query" in body.validated_data:
            nodes = queried_nodes(request, body.validated_data["query"])
            count = nodes.count()
            actions = shared_actions(user, nodes)
        else:
            uuids = body.validated_data["uuids"]
            nodes = File.objects.filter(
                pk__in=File.objects.filter(
                    accessible_files_q(user), pk__in=uuids
                ).values("pk")
            )
            count = len(uuids)
            actions = shared_actions(user, nodes, expected=count)
        answer = FileBatchActionsSerializer({"count": count, "actions": actions})
        return Response(answer.data)
