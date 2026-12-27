from contextlib import contextmanager

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.db.models.manager import BaseManager
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.fields import empty

from workspace.ai.services.image import (
    MAX_EDIT_SOURCE_BYTES,
    VALID_SIZES,
)
from workspace.common.qr import QR_IMAGE_KINDS
from workspace.common.serializers import (
    ActionSerializer,
    ApiModelSerializer,
    InstantField,
    SummaryField,
    UuidsOrQuerySerializer,
    ValuesField,
    named_one_way,
    unreachable,
)
from workspace.common.services.mentions import render_comment_body
from workspace.files.queries import (
    FilePermission,
    accessible_files_q,
    can_create_in,
    get_permission,
    reads_full_path,
    trash_permissions_bulk,
    visible_path,
)
from workspace.files.sensitivity import mark_sensitive, sensitive_level
from workspace.files.services import tree
from workspace.files.services.content_writes import update_content
from workspace.files.services.image_edits import (
    ROTATIONS,
    edit_problem,
    normalize_edit,
)
from workspace.files.services.listing import (
    ORDERINGS,
    SPECIALS,
    InvalidListing,
    ListingQuery,
    ListingView,
    listable_folder,
    queried_nodes,
)
from workspace.files.services.locking import (
    LockConflict,
    StaleContent,
    conflicting_lock,
)
from workspace.files.services.names import (
    FILE_NAME_TAKEN,
    FOLDER_NAME_TAKEN,
    GROUP_FOLDER_NAME_TAKEN,
    NameTaken,
    find_name_conflict,
)
from workspace.files.services.operations import (
    MAX_ITEMS,
    TARGETED_KINDS,
    TRANSFER_KINDS,
    TRASHED_KINDS,
)
from workspace.files.services.refusals import Refusal, Refused
from workspace.files.services.scanning.policy import QuarantinedSource
from workspace.files.services.sharing import share_link_url
from workspace.files.services.shortcuts import (
    UNAVAILABLE,
    ShortcutState,
    TargetUnreachable,
    attach_resolutions,
    create_shortcut,
    resolution_of,
)
from workspace.files.services.storage_analysis import (
    CATEGORY_META,
    CLEANUP_TYPES,
    EXTRA_COPIES,
    QUERY_MAX_LENGTH,
)
from workspace.files.services.thumbnails.generation import THUMBNAIL_SIZES
from workspace.files.services.transfers import OnConflict, move_item
from workspace.files.services.tree import GroupMismatch
from workspace.files.services.uploads import CHUNK_SIZE
from workspace.projects.models import Project
from workspace.projects.queries import user_project_ids
from workspace.projects.serializers import ProjectSummarySerializer
from workspace.users.queries import nameable_groups
from workspace.users.serializers import GroupSummarySerializer, UserSummarySerializer

from .filters import listing_filters
from .models import (
    File,
    FileComment,
    FileEvent,
    FileOperation,
    FileShare,
    FileShareLink,
    FileTag,
    Tag,
    UploadSession,
    canonical_name,
)

User = get_user_model()


class FileLocked(APIException):
    status_code = 423
    default_detail = gettext_lazy("File is locked by another user.")
    default_code = "locked"


class FileContentStale(APIException):
    status_code = 412
    default_detail = gettext_lazy("The file changed since it was loaded.")
    default_code = "precondition_failed"


# The columns a PATCH may write through the serializer. The primary key is out:
# a request may legitimately echo it, and ``update_fields`` rejects it.
_WRITABLE_COLUMNS = frozenset(
    field.name for field in File._meta.concrete_fields if not field.primary_key
)


def locked_payload(holder):
    """The 423 body, holder included so the UI can name who is editing."""
    body = {"detail": FileLocked.default_detail}
    if holder is not None:
        body["locked_by"] = UserSummarySerializer(holder).data
    return body


def ensure_unlocked(user, target):
    """Raise 423 unless *user* may write *target* right now."""
    holder = conflicting_lock(target, user)
    if holder is not None:
        raise FileLocked(locked_payload(holder))


def name_taken_error(error):
    """The 400 a taken name owes the client, built from constants only."""
    if error.among_group_roots:
        message = GROUP_FOLDER_NAME_TAKEN
    else:
        message = FOLDER_NAME_TAKEN if error.held_by_folder else FILE_NAME_TAKEN
    return serializers.ValidationError({"name": [message]})


@contextmanager
def name_refusals():
    """A name taken after validation passed answers like one taken before."""
    try:
        yield
    except NameTaken as error:
        raise name_taken_error(error) from error


def _rename(user, node, name):
    """Rename *node* the way every other path does: a move within its folder."""
    try:
        move_item(user, node, node.parent, name=name)
    except Refused as refusal:
        if refusal.reason == Refusal.NAME_TAKEN:
            held_by_folder = getattr(refusal.__cause__, "held_by_folder", False)
            message = FOLDER_NAME_TAKEN if held_by_folder else FILE_NAME_TAKEN
            raise serializers.ValidationError({"name": [message]}) from refusal
        if refusal.reason == Refusal.LOCKED:
            raise FileLocked(locked_payload(refusal.holder)) from refusal
        raise PermissionDenied(
            gettext("Renaming this file is not allowed.")
        ) from refusal


@contextmanager
def content_write_refusals():
    """Turn the service's refusals into the answers they owe the client.

    A content write is decided inside the write itself, so both refusals reach
    the caller as exceptions rather than as a return value - and every endpoint
    that writes content owes them the same two status codes.
    """
    try:
        yield
    except LockConflict as exc:
        raise FileLocked(locked_payload(exc.holder)) from exc
    except StaleContent as exc:
        raise FileContentStale(
            {
                "detail": FileContentStale.default_detail,
                "content_hash": exc.current_hash,
            }
        ) from exc
    except QuarantinedSource as exc:
        raise PermissionDenied(gettext("File is quarantined.")) from exc


def ensure_replaceable(user, target):
    """Raise unless *user* may overwrite *target*'s content right now."""
    permission = get_permission(user, target)
    if permission is None or permission < FilePermission.WRITE:
        raise PermissionDenied(gettext("You cannot replace the existing file."))
    ensure_unlocked(user, target)


def validate_node_name(value):
    """Refuse the path separators a name would be split on downstream.

    Returns *value* composed, the form node names are stored in.
    """
    if "/" in value:
        raise serializers.ValidationError(
            gettext("File and folder names must not contain '/'.")
        )
    if "\\" in value:
        raise serializers.ValidationError(
            gettext("File and folder names must not contain a backslash.")
        )
    if value in (".", ".."):
        raise serializers.ValidationError(
            gettext("File and folder names must not be '.' or '..'.")
        )
    return canonical_name(value)


def _require_annotation(obj, name):
    """Fetch an annotation from *obj* or raise a loud error.

    ``FileSerializer`` deliberately has no DB fallback when an annotation is
    missing - callers must pipe their queryset through
    ``annotate_for_serializer`` before handing it to the serializer.
    This helper turns a missing annotation into a clear exception instead of a
    silent N+1.
    """
    try:
        return getattr(obj, name)
    except AttributeError as exc:
        raise AttributeError(
            f"FileSerializer requires the {name!r} annotation. "
            f"Use annotate_for_serializer(qs, user) on the queryset."
        ) from exc


def _node_icon(node):
    from workspace.files.services.filetype import get_icon

    if node.node_type == File.NodeType.FOLDER:
        return node.icon or "folder"
    return get_icon(node.type or "")


def _node_color(node):
    from workspace.files.services.filetype import get_color

    if node.node_type == File.NodeType.FOLDER:
        return node.color or "text-warning"
    return get_color(node.type or "")


# What a shortcut shows when its viewer cannot reach the target.
UNREACHABLE_SHORTCUT_ICON = "link-2-off"


def _viewer(serializer):
    request = serializer.context.get("request")
    return getattr(request, "user", None)


class ReachableNodeField(serializers.PrimaryKeyRelatedField):
    """A live node the requesting user can reach.

    Any other uuid fails as a missing one, before any rule looks at the node:
    whatever answer a rule gave on a node out of reach would tell the caller
    that it exists.
    """

    def get_queryset(self):
        user = _viewer(self)
        if user is None:
            return File.objects.none()
        # distinct: the share branches of the access filter join one row per
        # share, and get() would find a node shared twice two times.
        return File.objects.filter(
            accessible_files_q(user), deleted_at__isnull=True
        ).distinct()


def _reachable_nodes(queryset, context):
    user = getattr(context.get("request"), "user", None)
    if user is None:
        return queryset.none()
    # distinct: the share branches of the access filter join one row per
    # share. Asked of one node by its key, where listing all a user can open
    # would read their whole library for every node a request names.
    return queryset.filter(accessible_files_q(user), deleted_at__isnull=True).distinct()


def _own_groups(queryset, context):
    return queryset.filter(user=context["request"].user)


def permission_name(permission):
    """A ``FilePermission`` as the API spells it; None for no access."""
    return None if permission is None else FilePermission(permission).name.lower()


PERMISSION_NAMES = [permission.name.lower() for permission in FilePermission]


class FolderSummarySerializer(serializers.Serializer):
    """A folder as a node names the one it sits in."""

    uuid = serializers.UUIDField()
    name = serializers.CharField()


class ParentField(SummaryField):
    """The folder a node sits in, a folder the caller can reach when written."""

    def __init__(self, **kwargs):
        super().__init__(
            FolderSummarySerializer,
            queryset=File.objects.all(),
            narrow=_reachable_nodes,
            **kwargs,
        )

    def get_attribute(self, instance):
        # The folders above a node reached through a share are its owner's:
        # neither their names nor their uuids.
        if instance.parent_id is None or not _require_annotation(
            instance, "full_path_visible"
        ):
            return None
        return {
            "uuid": instance.parent_id,
            "name": _require_annotation(instance, "parent_name"),
        }


class SensitiveField(serializers.BooleanField):
    """Whether previews of the file are blurred for those who asked for it."""

    # A form that does not send it says nothing, where a checkbox would say no.
    default_empty_html = empty

    def get_attribute(self, instance):
        return bool(sensitive_level(instance))


class FileTagSerializer(serializers.Serializer):
    """A tag of the caller's on a file."""

    uuid = serializers.UUIDField(source="tag.uuid")
    name = serializers.CharField(source="tag.name")
    icon = serializers.CharField(source="tag.icon")
    color = serializers.CharField(source="tag.color")
    source = serializers.ChoiceField(choices=FileTag.Source.choices)


class ShortcutTargetSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    name = serializers.CharField()
    node_type = serializers.ChoiceField(choices=File.NodeType.choices)
    parent = FolderSummarySerializer(allow_null=True)
    path = serializers.CharField()
    mime_type = serializers.CharField(allow_null=True)
    type = serializers.CharField(allow_null=True)
    category = serializers.CharField(allow_null=True)
    size = serializers.IntegerField(allow_null=True)
    type_icon = serializers.CharField()
    type_color = serializers.CharField()
    is_viewable = serializers.BooleanField()
    is_quarantined = serializers.BooleanField()
    has_thumbnail = serializers.BooleanField()


class ShortcutSerializer(serializers.Serializer):
    state = serializers.ChoiceField(
        choices=[(state.value, state.value) for state in ShortcutState]
    )
    target = ShortcutTargetSerializer(allow_null=True)


class FileListSerializer(serializers.ListSerializer):
    """Resolves the shortcuts and the caller's permissions of the page in one
    batch before serializing: each row would otherwise ask on its own."""

    def to_representation(self, data):
        iterable = data.all() if isinstance(data, BaseManager) else data
        items = list(iterable)
        user = _viewer(self)
        if user is not None:
            attach_resolutions(user, items)
            permissions = trash_permissions_bulk(user, items)
            for item in items:
                item.viewer_permission = permissions[item.pk]
        return [self.child.to_representation(item) for item in items]


class FileSerializer(ApiModelSerializer):
    # A default rather than `required=False` on both: the model's uniqueness
    # checks ask for a value of every column they compare.
    parent = ParentField(
        default=None,
        allow_null=True,
        help_text=(
            "The folder the node sits in, null at a root. A node that only "
            "reached the caller through a share has none of theirs."
        ),
    )
    owner = SummaryField(UserSummarySerializer, read_only=True)
    group = SummaryField(
        GroupSummarySerializer,
        queryset=Group.objects.all(),
        narrow=_own_groups,
        default=None,
        allow_null=True,
        help_text=(
            "The group whose folder holds the node, null in a personal tree. "
            "Set on creation only, and it must be the parent folder's."
        ),
    )
    file = serializers.FileField(
        write_only=True,
        required=False,
        allow_empty_file=True,
        help_text=(
            "The bytes of a new file, as multipart/form-data. A file created "
            "without them is empty."
        ),
    )
    is_folder = serializers.SerializerMethodField(
        help_text="True when node_type is 'folder'."
    )
    is_file = serializers.SerializerMethodField(
        help_text="True when node_type is 'file'."
    )
    is_favorite = serializers.SerializerMethodField(
        help_text="True when the current user has favorited this item."
    )
    is_viewable = serializers.SerializerMethodField(
        help_text="True if file can be viewed in browser."
    )
    content_url = serializers.SerializerMethodField(
        help_text="Where the bytes of the file are; null without any."
    )
    is_pinned = serializers.SerializerMethodField(
        help_text="True when the current user has pinned this folder to the sidebar."
    )
    is_shared = serializers.SerializerMethodField(
        help_text="True when the file has been shared with at least one user."
    )
    is_sensitive = SensitiveField(
        required=False,
        help_text=(
            "True when previews of the file are blurred for those who asked "
            "for it. Writing it wins over automatic detection."
        ),
    )
    permission = serializers.SerializerMethodField(
        help_text=(
            "What the caller may do: `view` reads, `write` also replaces the "
            "content, `edit` also renames, moves and trashes, `manage` also "
            "shares."
        )
    )
    tags = FileTagSerializer(source="file_tags", many=True, read_only=True)
    path = serializers.SerializerMethodField(
        help_text=(
            "Slash-separated path from the root of the owner's tree or the "
            "group folder. A node that only reached the user through a share "
            "carries its name alone: the folders above it are not theirs."
        )
    )
    has_children = serializers.SerializerMethodField(
        help_text="True when a folder contains child folders (folders only)."
    )
    scan_status = serializers.SerializerMethodField(
        help_text="Malware scan verdict: clean, infected, skipped, error, or empty when not scanned."
    )
    scan_signature = serializers.SerializerMethodField(
        help_text="Detected malware signature name, when the verdict is 'infected'."
    )
    is_quarantined = serializers.SerializerMethodField(
        help_text="True when the malware policy currently blocks this file."
    )
    processing_status = serializers.SerializerMethodField(
        help_text=(
            "Where the upload pipeline (malware scan, thumbnail, metadata) stands "
            "on the file's current content: pending, processing, ready, or "
            "quarantined when the malware policy blocks it."
        )
    )
    type_icon = serializers.SerializerMethodField(
        help_text="Lucide icon for the entry: the folder's own icon, or the one the file type registry resolves."
    )
    type_color = serializers.SerializerMethodField(
        help_text="Tailwind text color class that goes with type_icon."
    )
    shortcut_target = ReachableNodeField(
        required=False,
        write_only=True,
        help_text=(
            "For node_type 'shortcut', the file or folder it opens: one the "
            "caller can open. Set on creation only. A shortcut to a shortcut "
            "points at that shortcut's target."
        ),
    )
    shortcut = serializers.SerializerMethodField(
        help_text=(
            "Null unless node_type is 'shortcut'. Otherwise 'state' is 'ok' "
            "when the caller can open the target, 'trashed' when it sits in a "
            "trash they can restore it from, 'unavailable' otherwise, and "
            "'target' describes the target in the first two states only. "
            "A shortcut has no content: open the target by its own uuid."
        )
    )
    on_conflict = serializers.ChoiceField(
        choices=["error", "rename", "replace"],
        default="error",
        write_only=True,
        required=False,
        help_text=(
            "What to do when a file with the same name already exists in the "
            "target folder, on creation: 'error' rejects the request "
            "(default), 'rename' stores the file under a free 'name "
            "(Copy).ext' variant, 'replace' writes the content into the "
            "existing file and answers 200 with it."
        ),
    )

    class Meta:
        model = File
        fields = [
            "uuid",
            "name",
            "node_type",
            "parent",
            "file",
            "size",
            "mime_type",
            "type",
            "content_hash",
            "icon",
            "color",
            "owner",
            "group",
            "created_at",
            "updated_at",
            "deleted_at",
            "path",
            "is_folder",
            "is_file",
            "is_favorite",
            "category",
            "is_viewable",
            "content_url",
            "is_pinned",
            "is_shared",
            "is_sensitive",
            "permission",
            "tags",
            "has_children",
            "on_conflict",
            "scan_status",
            "scan_signature",
            "is_quarantined",
            "processing_status",
            "type_icon",
            "type_color",
            "has_thumbnail",
            "image_edit",
            "shortcut_target",
            "shortcut",
        ]
        list_serializer_class = FileListSerializer
        read_only_fields = [
            "has_thumbnail",
            "image_edit",
            "created_at",
            "updated_at",
            "deleted_at",
            "size",
            "content_hash",
            "path",
            "category",
        ]
        extra_kwargs = {
            "uuid": {
                "help_text": "Unique identifier. Generated by the server if omitted."
            },
            "name": {"help_text": "Display name of the file or folder."},
            "node_type": {"help_text": "One of 'file', 'folder' or 'shortcut'."},
            "size": {"help_text": "File size in bytes."},
            "content_hash": {
                "help_text": "SHA-256 hex digest of the content. Empty for folders."
            },
            "mime_type": {"help_text": "MIME type for file nodes."},
            "created_at": {"help_text": "Creation timestamp."},
            "updated_at": {"help_text": "Last update timestamp."},
        }

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_folder(self, obj):
        return obj.is_folder()

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_file(self, obj):
        return obj.is_file()

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_favorite(self, obj):
        return bool(_require_annotation(obj, "is_favorite"))

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_viewable(self, obj):
        from workspace.files.services.scanning.policy import is_blocked

        if is_blocked(obj):
            return False
        # Delegate to the model so the MIME fallback (for 'unknown'/empty type)
        # and the non-FILE guard stay in one place. File.is_viewable() already
        # returns False for folders.
        return obj.is_viewable()

    @extend_schema_field(serializers.ChoiceField(choices=PERMISSION_NAMES))
    def get_permission(self, obj):
        if not hasattr(obj, "viewer_permission"):
            user = _viewer(self)
            obj.viewer_permission = (
                None if user is None else trash_permissions_bulk(user, [obj])[obj.pk]
            )
        return permission_name(obj.viewer_permission)

    def _resolution(self, obj):
        user = _viewer(self)
        if user is None:
            return UNAVAILABLE
        return resolution_of(user, obj)

    @extend_schema_field(OpenApiTypes.STR)
    def get_type_icon(self, obj):
        if obj.node_type == File.NodeType.SHORTCUT:
            target = self._resolution(obj).target
            return _node_icon(target) if target else UNREACHABLE_SHORTCUT_ICON
        return _node_icon(obj)

    @extend_schema_field(OpenApiTypes.STR)
    def get_type_color(self, obj):
        if obj.node_type == File.NodeType.SHORTCUT:
            target = self._resolution(obj).target
            return _node_color(target) if target else _node_color(obj)
        return _node_color(obj)

    @extend_schema_field(ShortcutSerializer(allow_null=True))
    def get_shortcut(self, obj):
        from workspace.files.services.scanning.policy import is_blocked

        if obj.node_type != File.NodeType.SHORTCUT:
            return None
        resolution = self._resolution(obj)
        target = resolution.target
        if target is None:
            return ShortcutSerializer({"state": resolution.state, "target": None}).data
        # The folders above a node reached through a share are the owner's:
        # neither their names nor their uuids.
        parent = None
        if reads_full_path(resolution.permission) and target.parent_id:
            parent = {"uuid": target.parent_id, "name": target.parent.name}
        return ShortcutSerializer(
            {
                "state": resolution.state,
                "target": {
                    "uuid": target.uuid,
                    "name": target.name,
                    "node_type": target.node_type,
                    "parent": parent,
                    "path": visible_path(target, resolution.permission),
                    "mime_type": target.mime_type,
                    "type": target.type,
                    "category": target.category,
                    "size": target.size,
                    "type_icon": _node_icon(target),
                    "type_color": _node_color(target),
                    "is_viewable": not is_blocked(target) and target.is_viewable(),
                    "is_quarantined": is_blocked(target),
                    "has_thumbnail": target.has_thumbnail,
                },
            }
        ).data

    @extend_schema_field(OpenApiTypes.STR)
    def get_content_url(self, obj):
        from workspace.files.services.scanning.policy import is_blocked

        if is_blocked(obj):
            return None
        if obj.node_type == File.NodeType.FILE and obj.content:
            return reverse("file-content", kwargs={"uuid": obj.uuid})
        return None

    @extend_schema_field(OpenApiTypes.STR)
    def get_scan_status(self, obj):
        from workspace.files.models import FileScan
        from workspace.files.services.scanning.policy import scan_enabled

        if not scan_enabled():
            return ""
        try:
            return obj.scan.status
        except FileScan.DoesNotExist:
            return ""

    @extend_schema_field(OpenApiTypes.STR)
    def get_scan_signature(self, obj):
        from workspace.files.models import FileScan
        from workspace.files.services.scanning.policy import scan_enabled

        if not scan_enabled():
            return ""
        try:
            return obj.scan.signature
        except FileScan.DoesNotExist:
            return ""

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_quarantined(self, obj):
        from workspace.files.services.scanning.policy import is_blocked

        return is_blocked(obj)

    @extend_schema_field(
        serializers.ChoiceField(choices=[*File.ProcessingStatus.values, "quarantined"])
    )
    def get_processing_status(self, obj):
        return obj.effective_processing_status()

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_pinned(self, obj):
        if obj.node_type != File.NodeType.FOLDER:
            return False
        return bool(_require_annotation(obj, "is_pinned"))

    @extend_schema_field(OpenApiTypes.STR)
    def get_path(self, obj):
        if _require_annotation(obj, "full_path_visible"):
            return obj.path
        return obj.name

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_shared(self, obj):
        return bool(_require_annotation(obj, "is_shared"))

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_has_children(self, obj):
        if obj.node_type != File.NodeType.FOLDER:
            return False
        return bool(_require_annotation(obj, "has_children"))

    def validate_name(self, value):
        return validate_node_name(value)

    def validate(self, attrs):
        # A request knob, never a model attribute: pop it before the
        # ModelSerializer machinery sees it. Only creation honours it; a
        # rename keeps rejecting collisions.
        on_conflict = attrs.pop("on_conflict", "error")
        if self.instance is not None:
            on_conflict = "error"
        self._on_conflict = on_conflict
        if self.instance is not None:
            errors = {}
            initial_data = self.initial_data or {}

            if "uuid" in initial_data:
                incoming_uuid = str(initial_data.get("uuid")).lower()
                if incoming_uuid != str(self.instance.uuid).lower():
                    errors["uuid"] = [gettext("This cannot be changed.")]

            if "node_type" in initial_data:
                if str(initial_data.get("node_type")) != self.instance.node_type:
                    errors["node_type"] = [gettext("This cannot be changed.")]

            if "group" in attrs:
                attrs.pop("group")
                errors["group"] = [gettext("This cannot be changed.")]

            # Unchanged is not a move: a client may send the row back whole.
            if "parent" in attrs and attrs.pop("parent") != self.instance.parent:
                errors["parent"] = [
                    gettext("Move items through /api/v1/files/operations.")
                ]

            if "shortcut_target" in attrs:
                errors["shortcut_target"] = [gettext("This cannot be changed.")]

            if "file" in attrs:
                errors["file"] = [
                    gettext("Replace the content with a PUT on the file's /content.")
                ]

            if errors:
                raise serializers.ValidationError(errors)
        elif "is_sensitive" in attrs:
            raise serializers.ValidationError(
                {
                    "is_sensitive": [
                        gettext("A file is marked once it has been created.")
                    ]
                }
            )

        node_type = attrs.get("node_type")
        instance = self.instance
        if instance is not None and node_type is None:
            node_type = instance.node_type
        if instance is None:
            self._validate_shortcut_shape(node_type, attrs, on_conflict)

        parent = attrs.get("parent")
        if (
            instance is None
            and parent is not None
            and not can_create_in(self.context["request"].user, parent)
        ):
            # Same answer as a UUID that matches no row: the refusal must not
            # reveal that someone else's folder exists.
            raise unreachable("parent")
        if instance is None:
            try:
                tree.node_group(parent, attrs.get("group"))
            except GroupMismatch as error:
                raise serializers.ValidationError(
                    {"group": [gettext("The group must be the parent folder's group.")]}
                ) from error

        # Validate file name uniqueness
        if node_type == File.NodeType.FILE:
            name = attrs.get("name") or (instance.name if instance else None)
            parent = instance.parent if instance else attrs.get("parent")
            owner = instance.owner if instance else self.context["request"].user
            if name:
                conflict = find_name_conflict(
                    owner, parent, name, exclude_pk=instance.pk if instance else None
                )
                # A create told to rename picks the free name at its INSERT.
                if conflict is not None and on_conflict != "rename":
                    if on_conflict == "replace":
                        if attrs.get("file") is None:
                            raise serializers.ValidationError(
                                {
                                    "file": [
                                        gettext(
                                            "Content is required to replace "
                                            "the existing file."
                                        )
                                    ]
                                }
                            )
                        self._replace_target = conflict
                    else:
                        raise serializers.ValidationError(
                            {
                                "name": [
                                    gettext(
                                        "A file with the same name already "
                                        "exists in this folder."
                                    )
                                ]
                            }
                        )

        return super().validate(attrs)

    @staticmethod
    def _validate_shortcut_shape(node_type, attrs, on_conflict):
        """A new shortcut names a target and carries nothing else; a new file
        or folder names none."""
        if node_type != File.NodeType.SHORTCUT:
            if attrs.get("shortcut_target") is not None:
                raise serializers.ValidationError(
                    {"shortcut_target": [gettext("Only a shortcut has a target.")]}
                )
            return
        if attrs.get("shortcut_target") is None:
            raise serializers.ValidationError(
                {"shortcut_target": [gettext("A shortcut needs a target.")]}
            )
        if attrs.get("file") is not None:
            raise serializers.ValidationError(
                {"file": [gettext("A shortcut has no content.")]}
            )
        if on_conflict == "replace":
            raise serializers.ValidationError(
                {"on_conflict": [gettext("A shortcut cannot replace a file.")]}
            )
        if attrs.get("parent") is None and attrs.get("group") is not None:
            # At the root, a group node is the group's own root folder.
            raise serializers.ValidationError(
                {"group": [gettext("A shortcut must go in a folder of the group.")]}
            )

    def _create_shortcut(self, owner, validated_data):
        target = validated_data["shortcut_target"]
        try:
            with name_refusals():
                return create_shortcut(
                    owner,
                    target,
                    validated_data.get("parent"),
                    name=validated_data["name"],
                    group=validated_data.get("group"),
                    acting_user=owner,
                    keep_both=self._on_conflict == "rename",
                )
        except TargetUnreachable as error:
            # The answer a UUID matching no row gets: refusing differently
            # would confirm that a node the caller cannot open exists.
            raise unreachable("shortcut_target") from error

    def create(self, validated_data):
        owner = self.context["request"].user
        node_type = validated_data.get("node_type")
        group = validated_data.get("group")

        replace_target = getattr(self, "_replace_target", None)
        if replace_target is not None:
            return self._replace_existing(replace_target, validated_data)

        if node_type == File.NodeType.SHORTCUT:
            return self._create_shortcut(owner, validated_data)
        if node_type == File.NodeType.FOLDER:
            with name_refusals():
                return tree.create_folder(
                    owner=owner,
                    name=validated_data["name"],
                    parent=validated_data.get("parent"),
                    icon=validated_data.get("icon"),
                    color=validated_data.get("color"),
                    group=group,
                    acting_user=owner,
                )
        # A file sent without bytes is an empty file, not a row without content.
        content = validated_data.get("file")
        if content is None:
            content = ContentFile(b"", name=validated_data["name"])
        try:
            return tree.create_file(
                owner=owner,
                name=validated_data["name"],
                parent=validated_data.get("parent"),
                content=content,
                mime_type=validated_data.get("mime_type"),
                group=group,
                acting_user=owner,
                keep_both=self._on_conflict == "rename",
            )
        except NameTaken as error:
            # Free when validated, taken since by an upload that won the
            # race: replacing it is what this one asked for.
            winner = None
            if self._on_conflict == "replace" and "file" in validated_data:
                winner = find_name_conflict(
                    owner, validated_data.get("parent"), validated_data["name"]
                )
            if winner is None:
                raise name_taken_error(error) from error
            return self._replace_existing(winner, validated_data)

    def _replace_existing(self, target, validated_data):
        """Write the upload into the same-name file instead of a new row.

        Sets ``replaced_existing`` so the view can answer 200 rather than 201.
        """
        user = self.context["request"].user
        ensure_replaceable(user, target)
        with content_write_refusals():
            update_content(
                target,
                validated_data["file"],
                name=target.name,
                mime_type=validated_data.get("mime_type"),
                acting_user=user,
                expected_hash=self.context.get("expected_content_hash"),
            )
        self.replaced_existing = True
        return target

    def update(self, instance, validated_data):
        acting_user = self.context["request"].user
        ensure_unlocked(acting_user, instance)
        sensitive = validated_data.pop("is_sensitive", None)

        if "name" in validated_data and validated_data["name"] != instance.name:
            _rename(acting_user, instance, validated_data["name"])

        # DRF's update() ends in a bare save(), which writes every column back
        # from an instance loaded when the request began: a PATCH that only
        # renames or recolours would revert a lock, or the content columns of
        # a save, that landed while it was in flight.
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        touched = [attr for attr in validated_data if attr in _WRITABLE_COLUMNS]
        if touched:
            instance.save(update_fields=touched)
        if sensitive is not None:
            mark_sensitive([instance.pk], sensitive)
        return instance


class FileCommentSerializer(ApiModelSerializer):
    author = UserSummarySerializer(read_only=True)
    body_html = serializers.SerializerMethodField()

    class Meta:
        model = FileComment
        fields = [
            "uuid",
            "file",
            "author",
            "body",
            "body_html",
            "edited_at",
            "created_at",
        ]
        read_only_fields = ["uuid", "file", "edited_at", "created_at"]

    @extend_schema_field(OpenApiTypes.STR)
    def get_body_html(self, obj):
        return render_comment_body(obj.body, self.context.get("mention_map") or {})


class ImageCropSerializer(serializers.Serializer):
    """A rectangle in fractions of the rotated image (services/image_edits.py)."""

    x = serializers.FloatField(min_value=0, max_value=1)
    y = serializers.FloatField(min_value=0, max_value=1)
    width = serializers.FloatField(min_value=0, max_value=1)
    height = serializers.FloatField(min_value=0, max_value=1)


class ImageEditSerializer(serializers.Serializer):
    """Validate ``PUT /api/v1/files/<uuid>/image-edit`` into its stored form."""

    rotation = serializers.ChoiceField(choices=ROTATIONS, default=0)
    crop = ImageCropSerializer(required=False, allow_null=True, default=None)

    def validate(self, attrs):
        problem = edit_problem(attrs["rotation"], attrs["crop"])
        if problem is not None:
            raise serializers.ValidationError(problem)
        return {"edit": normalize_edit(attrs["rotation"], attrs["crop"])}


class ImageRotateSerializer(serializers.Serializer):
    """``POST /api/v1/files/<uuid>/image-edit/rotate``: clockwise quarter turns."""

    quarter_turns = serializers.ChoiceField(choices=(-1, 1))


class UploadSessionCreateSerializer(serializers.Serializer):
    uuid = serializers.UUIDField(
        required=False,
        help_text=(
            "Identifier the client picks for the session. Opening again under "
            "the same one answers with that session instead of a second one, so "
            "an open whose answer was lost can be retried."
        ),
    )
    name = serializers.CharField(max_length=255, help_text="Name of the file.")
    parent = serializers.UUIDField(
        required=False,
        allow_null=True,
        help_text="Folder the file goes in; omitted for the root.",
    )
    size = serializers.IntegerField(
        min_value=1, help_text="Size of the whole file in bytes."
    )
    on_conflict = serializers.ChoiceField(
        choices=UploadSession.OnConflict.choices,
        default=UploadSession.OnConflict.ERROR,
        help_text=(
            "What finalizing does when the name is taken, as on a regular "
            "upload: 'error', 'rename' or 'replace'."
        ),
    )
    mime_type = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
        help_text="Media type the client declares for the file.",
    )

    def validate_name(self, value):
        return validate_node_name(value)


class UploadSessionSerializer(serializers.ModelSerializer):
    offset = serializers.IntegerField(
        source="received",
        help_text="Bytes received so far: where the next chunk starts.",
    )
    chunk_size = serializers.SerializerMethodField(
        help_text="Bytes the client should send per chunk."
    )
    completed = serializers.SerializerMethodField(
        help_text="True once the session was finalized."
    )

    class Meta:
        model = UploadSession
        fields = [
            "uuid",
            "name",
            "parent",
            "size",
            "offset",
            "chunk_size",
            "on_conflict",
            "completed",
            "created_at",
        ]
        read_only_fields = fields

    @extend_schema_field(OpenApiTypes.INT)
    def get_chunk_size(self, obj):
        return CHUNK_SIZE

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_completed(self, obj):
        return obj.completed_at is not None


# --- a listing, named in a body ----------------------------------------------------


class ListingQuerySerializer(serializers.Serializer):
    """A listing of the file browser, for what acts on every node it holds:
    which one, the toolbar's filters, and the nodes left out one by one.

    Validates into a ``ListingQuery`` (services/listing.py).
    """

    folder = serializers.UUIDField(
        required=False,
        help_text=(
            "A folder: the nodes it holds. Without `folder`, `tag` or `view`, "
            "the listing is the caller's root."
        ),
    )
    tag = serializers.UUIDField(
        required=False,
        help_text="One of the caller's tags: their files and folders carrying it.",
    )
    view = serializers.ChoiceField(
        choices=SPECIALS,
        required=False,
        help_text=(
            "`favorites`, `recent`, `shared` for what others shared with the "
            "caller, or `trash`."
        ),
    )
    q = serializers.CharField(
        required=False, allow_blank=True, help_text="A fragment of the name."
    )
    node_type = serializers.ListField(
        child=serializers.ChoiceField(choices=File.NodeType.choices), required=False
    )
    favorite = serializers.BooleanField(required=False)
    with_tag = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        help_text="The caller's tags: the nodes carrying one of them.",
    )
    include_hidden = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Also the nodes whose name starts with a dot.",
    )
    exclude = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        max_length=1000,
        help_text="Nodes of the listing to leave out.",
    )
    ordering = serializers.ChoiceField(
        choices=ORDERINGS,
        required=False,
        help_text=(
            "The order its nodes are taken in, where one matters (the items "
            "of an operation, the entries of an archive): a sort of the "
            "listing, `-` first for the other way. The listing's own order "
            "without it."
        ),
    )

    def validate_folder(self, uuid):
        folder = listable_folder(self.context["request"].user, uuid)
        if folder is None:
            raise unreachable()
        return folder

    def validate_tag(self, uuid):
        tag = Tag.objects.filter(owner=self.context["request"].user, pk=uuid).first()
        if tag is None:
            raise unreachable()
        return tag

    def validate(self, attrs):
        named = [name for name in ("folder", "tag", "view") if name in attrs]
        if len(named) > 1:
            message = gettext("A listing is one folder, one tag or one view.")
            raise serializers.ValidationError({name: [message] for name in named[1:]})
        query = ListingQuery(
            view=ListingView(
                tag=attrs.get("tag"),
                special=attrs.get("view"),
                folder=attrs.get("folder"),
            ),
            filters=listing_filters(
                q=attrs.get("q", ""),
                node_type=attrs.get("node_type", ()),
                favorite=attrs.get("favorite"),
                with_tag=attrs.get("with_tag", ()),
                ordering=attrs.get("ordering", ""),
            ),
            include_hidden=attrs["include_hidden"],
            exclude=tuple(attrs.get("exclude", ())),
        )
        try:
            queried_nodes(self.context["request"], query)
        except InvalidListing as refused:
            # The one refusal left to the listing itself: a sort its view
            # does not have (nothing in the trash is starred).
            invalid = self.fields["ordering"].error_messages["invalid_choice"]
            raise serializers.ValidationError(
                {"ordering": [invalid.format(input=attrs.get("ordering"))]}
            ) from refused
        return query


OPERATION_ERROR_MESSAGES = {
    "not_found": gettext_lazy("This item no longer exists."),
    "timeout": gettext_lazy("This item took too long and was left as it was."),
    "failed": gettext_lazy("Something went wrong with this item."),
    Refusal.NOT_ALLOWED: gettext_lazy("You are not allowed to do this with this item."),
    Refusal.TARGET: gettext_lazy("The destination folder is no longer available."),
    Refusal.INTO_ITSELF: gettext_lazy("A folder cannot go inside itself."),
    Refusal.NAME_TAKEN: gettext_lazy(
        "The destination already holds an item with this name."
    ),
    Refusal.NO_CONTENT: gettext_lazy("This file has no content to copy."),
    Refusal.NOT_REPLACEABLE: gettext_lazy("You cannot replace the existing file."),
    Refusal.LOCKED: gettext_lazy("The file is locked by someone else."),
    Refusal.STALE: gettext_lazy("The existing file changed in the meantime."),
    Refusal.QUARANTINED: gettext_lazy("File is quarantined."),
    Refusal.QUOTA: gettext_lazy("There is not enough storage space left."),
    Refusal.GROUP_ROOT: gettext_lazy("The root folder of a group stays where it is."),
    Refusal.ARCHIVE_TOO_LARGE: gettext_lazy("The archive is too large to extract."),
    Refusal.ARCHIVE_TOO_MANY_ENTRIES: gettext_lazy(
        "The archive holds too many entries to extract."
    ),
    Refusal.ARCHIVE_INVALID: gettext_lazy("The archive cannot be read."),
    Refusal.NOT_CONVERTIBLE: gettext_lazy("This file cannot be converted."),
}


class ConversionSerializer(serializers.Serializer):
    id = serializers.CharField(help_text="Stable identifier of the conversion.")
    types = serializers.ListField(
        child=serializers.CharField(),
        source="labels",
        help_text="Content types (a file's 'type') the conversion takes.",
    )
    extension = serializers.CharField(
        help_text="Extension of the converted file, without its dot."
    )
    max_size = serializers.IntegerField(
        help_text="Size in bytes past which a file is left as it is."
    )
    description = serializers.CharField(
        help_text="What becomes of a file, in the caller's language."
    )


TRANSFER_CONFLICT_CHOICES = [(choice.value, choice.value) for choice in OnConflict]


class FileOperationItemSerializer(serializers.Serializer):
    uuid = serializers.UUIDField(help_text="File or folder to act on.")
    on_conflict = serializers.ChoiceField(
        choices=TRANSFER_CONFLICT_CHOICES,
        required=False,
        help_text=(
            "What to do when the destination already holds the name: 'rename', "
            "'replace', 'skip' or 'error'. Defaults to 'rename' for a copy and "
            "to 'error' for a move; no other kind takes it."
        ),
    )


class StorageCleanupSerializer(serializers.Serializer):
    """The files a one-click cleanup of the storage analysis acts on.

    Validates ``folder`` into the folder itself.
    """

    folder = serializers.UUIDField(
        required=False,
        help_text="The folder analysed; the caller's personal files without it.",
    )
    type = serializers.ChoiceField(
        choices=CLEANUP_TYPES,
        help_text=(
            "`extra_copies`: every copy of a group of identical files but one, "
            "the oldest unless `keep` names another. `optimizable`: every file "
            "a conversion makes smaller."
        ),
    )
    keep = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        max_length=1000,
        help_text=(
            "With `extra_copies`: copies to keep in place of the oldest of their group."
        ),
    )
    content_hash = serializers.CharField(
        required=False,
        max_length=128,
        help_text="With `extra_copies`: only the group of copies of this content.",
    )

    def validate_folder(self, uuid):
        folder = listable_folder(self.context["request"].user, uuid)
        if folder is None:
            raise unreachable()
        return folder

    def validate(self, attrs):
        if attrs["type"] != EXTRA_COPIES:
            errors = {
                name: [gettext("Only a cleanup of extra copies takes it.")]
                for name in ("keep", "content_hash")
                if name in attrs
            }
            if errors:
                raise serializers.ValidationError(errors)
        return attrs


class FileOperationCreateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=FileOperation.Kind.choices)
    target = serializers.UUIDField(
        allow_null=True,
        required=False,
        help_text=(
            "Destination folder of a move, a copy or an extraction, null for "
            "the root. Required for those kinds, refused for the others."
        ),
    )
    items = FileOperationItemSerializer(
        many=True,
        max_length=MAX_ITEMS,
        required=False,
        help_text=(
            "The files and folders to act on. Emptying the trash takes none: "
            "it acts on the caller's whole trash."
        ),
    )
    query = ListingQuerySerializer(
        required=False,
        help_text=(
            "In place of `items`: a listing, to act on every node it holds "
            "when the request is served, however many."
        ),
    )
    storage = StorageCleanupSerializer(
        required=False,
        help_text=(
            "In place of `items`: a cleanup of the storage analysis, to act on "
            "every file it names when the request is served, however many."
        ),
    )
    on_conflict = serializers.ChoiceField(
        choices=TRANSFER_CONFLICT_CHOICES,
        required=False,
        help_text=(
            "With `query` or `storage`, the conflict choice of every node it "
            "names; each item of `items` carries its own."
        ),
    )

    def validate(self, attrs):
        kind = attrs["kind"]
        items = attrs.get("items", [])
        errors = {}
        if "storage" in attrs:
            if "query" in attrs or "items" in attrs:
                raise serializers.ValidationError(
                    {
                        "storage": [
                            gettext(
                                "Name the items one by one, by a listing or by "
                                "a cleanup: one of the three."
                            )
                        ]
                    }
                )
            return self._validate_named(attrs, "storage")
        if "query" in attrs:
            named_one_way(self, attrs, rows="items")
            return self._validate_named(attrs, "query")
        if "on_conflict" in attrs:
            raise serializers.ValidationError(
                {"on_conflict": [gettext("Each item carries its own conflict choice.")]}
            )
        if kind in TARGETED_KINDS:
            # A client that forgot the destination must not have its files
            # sent to the root.
            if "target" not in attrs:
                errors["target"] = [self.fields["target"].error_messages["required"]]
        elif attrs.get("target") is not None:
            errors["target"] = [gettext("This kind of operation has no destination.")]
        if kind == FileOperation.Kind.EMPTY_TRASH:
            if items:
                errors["items"] = [
                    gettext("Emptying the trash does not take a list of items.")
                ]
        elif not items:
            errors["items"] = [gettext("Pick at least one item.")]
        else:
            uuids = [item["uuid"] for item in items]
            if len(set(uuids)) != len(uuids):
                errors["items"] = [gettext("An item is listed twice.")]
            elif kind not in TRANSFER_KINDS and any(
                "on_conflict" in item for item in items
            ):
                errors["items"] = [
                    gettext("Only a move or a copy takes a conflict choice.")
                ]
        if errors:
            raise serializers.ValidationError(errors)
        attrs["items"] = items
        return attrs

    def _validate_named(self, attrs, named):
        """*attrs* naming its items all at once, under *named*."""
        kind = attrs["kind"]
        errors = {}
        if kind in TARGETED_KINDS:
            if "target" not in attrs:
                errors["target"] = [self.fields["target"].error_messages["required"]]
        elif attrs.get("target") is not None:
            errors["target"] = [gettext("This kind of operation has no destination.")]
        if kind == FileOperation.Kind.EMPTY_TRASH:
            errors[named] = [
                gettext("Emptying the trash does not take a list of items.")
            ]
        elif named == "storage" and kind in TRASHED_KINDS:
            errors[named] = [
                gettext("A cleanup names files that are not in the trash.")
            ]
        if kind not in TRANSFER_KINDS and "on_conflict" in attrs:
            errors["on_conflict"] = [
                gettext("Only a move or a copy takes a conflict choice.")
            ]
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class FileOperationSerializer(serializers.ModelSerializer):
    target = serializers.UUIDField(
        source="target_uuid", help_text="Destination folder; null for the root."
    )
    errors = serializers.SerializerMethodField(
        help_text=(
            "The items that did not go through, each with a reason code and "
            "its message. Capped: 'counts.failed' is the real number."
        )
    )
    cancel_requested = serializers.SerializerMethodField(
        help_text="True once a cancellation was asked for."
    )

    class Meta:
        model = FileOperation
        fields = [
            "uuid",
            "kind",
            "status",
            "target",
            "target_name",
            "total",
            "processed",
            "bytes_total",
            "bytes_done",
            "counts",
            "errors",
            "cancel_requested",
            "created_at",
            "finished_at",
        ]
        read_only_fields = fields
        extra_kwargs = {
            "counts": {
                "help_text": (
                    "How many items ended each way: done, replaced, renamed, "
                    "skipped or failed. 'left_out' counts files instead: those "
                    "in quarantine a folder copy left behind."
                )
            }
        }

    @extend_schema_field(
        {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "uuid": {"type": "string", "format": "uuid"},
                    "name": {"type": "string"},
                    "reason": {"type": "string"},
                    "message": {"type": "string"},
                },
            },
        }
    )
    def get_errors(self, obj):
        return [
            {
                **error,
                "message": str(
                    OPERATION_ERROR_MESSAGES.get(
                        error["reason"], OPERATION_ERROR_MESSAGES["failed"]
                    )
                ),
            }
            for error in obj.errors
        ]

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_cancel_requested(self, obj):
        return obj.cancel_requested_at is not None


class ShareLinkCreateSerializer(serializers.Serializer):
    """The options of a new public link, typed. Which combinations a link may
    carry is the service's rule (``sharing.create_share_link``)."""

    password = serializers.CharField(
        required=False, allow_blank=True, default="", trim_whitespace=False
    )
    expires_at = serializers.DateTimeField(
        required=False, allow_null=True, default=None
    )
    mode = serializers.ChoiceField(
        choices=FileShareLink.Mode.choices,
        required=False,
        allow_null=True,
        default=FileShareLink.Mode.READ,
    )
    max_file_bytes = serializers.IntegerField(
        required=False, allow_null=True, default=None
    )
    max_file_count = serializers.IntegerField(
        required=False, allow_null=True, default=None
    )


class SharedNodeSerializer(serializers.Serializer):
    """The file or the folder a share or a public link is about."""

    uuid = serializers.UUIDField()
    name = serializers.CharField()
    node_type = serializers.ChoiceField(choices=File.NodeType.choices)
    type = serializers.CharField()


class ShareLinkSerializer(ApiModelSerializer):
    file = SummaryField(SharedNodeSerializer, read_only=True)
    url = serializers.SerializerMethodField()
    qrcode_url = serializers.SerializerMethodField()
    has_password = serializers.BooleanField(read_only=True)
    is_expired = serializers.BooleanField(read_only=True)

    class Meta:
        model = FileShareLink
        fields = [
            "uuid",
            "file",
            "token",
            "url",
            "qrcode_url",
            "mode",
            "max_file_bytes",
            "max_file_count",
            "upload_count",
            "has_password",
            "expires_at",
            "is_expired",
            "view_count",
            "last_accessed_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_url(self, link) -> str:
        return share_link_url(self.context["request"], link)

    def get_qrcode_url(self, link) -> str:
        return reverse("share-link-qrcode", kwargs={"uuid": link.uuid})


class ShareLinkQRCodeQuerySerializer(serializers.Serializer):
    kind = serializers.ChoiceField(
        choices=QR_IMAGE_KINDS,
        default="svg",
        help_text="`svg` to show the code in a page, `png` to save or print it.",
    )


# --- tags --------------------------------------------------------------------------


def _own_tags(queryset, context):
    return queryset.filter(owner=context["request"].user)


class TagSerializer(ApiModelSerializer):
    file_count = serializers.SerializerMethodField()

    class Meta:
        model = Tag
        fields = [
            "uuid",
            "name",
            "icon",
            "color",
            "is_favorite",
            "file_count",
            "created_at",
        ]
        read_only_fields = ["uuid", "created_at"]

    def get_file_count(self, tag) -> int:
        # Annotated by `tags_with_usage`; a tag answered by a write has not
        # been counted and reports zero.
        return getattr(tag, "file_count", 0)

    def validate_name(self, value):
        taken = Tag.objects.filter(owner=self.context["request"].user, name=value)
        if self.instance:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(
                gettext("A tag with this name already exists.")
            )
        return value


@extend_schema_field(OpenApiTypes.UUID)
class OwnTagField(serializers.PrimaryKeyRelatedField):
    """One of the caller's tags; anyone else's reads as unknown."""

    def get_queryset(self):
        return _own_tags(Tag.objects.all(), self.context)


class TagMergeSerializer(serializers.Serializer):
    into = OwnTagField(help_text="The tag that takes over every assignment.")


class FileTaggingSerializer(serializers.Serializer):
    tag = OwnTagField()


class FileMarkingSerializer(serializers.Serializer):
    is_sensitive = serializers.BooleanField()


# --- shares ------------------------------------------------------------------------


def _active_users(queryset, context):
    return queryset.filter(is_active=True)


def _nameable_groups(queryset, context):
    return queryset.filter(pk__in=nameable_groups(context["request"].user))


def _own_projects(queryset, context):
    return queryset.filter(pk__in=user_project_ids(context["request"].user))


SHARE_TARGETS = {
    "user": "shared_with",
    "group": "shared_with_group",
    "project": "shared_with_project",
}


class FileShareSerializer(ApiModelSerializer):
    file = SummaryField(SharedNodeSerializer, read_only=True)
    user = SummaryField(
        UserSummarySerializer,
        source="shared_with",
        queryset=User.objects.all(),
        narrow=_active_users,
        required=False,
        allow_null=True,
    )
    group = SummaryField(
        GroupSummarySerializer,
        source="shared_with_group",
        queryset=Group.objects.all(),
        narrow=_nameable_groups,
        required=False,
        allow_null=True,
    )
    project = SummaryField(
        ProjectSummarySerializer,
        source="shared_with_project",
        queryset=Project.objects.all(),
        narrow=_own_projects,
        required=False,
        allow_null=True,
    )

    class Meta:
        model = FileShare
        fields = [
            "uuid",
            "file",
            "user",
            "group",
            "project",
            "permission",
            "created_at",
        ]
        read_only_fields = ["uuid", "created_at"]
        # The model's own checks would name the columns, not the fields.
        validators = []

    def validate(self, attrs):
        targets = {
            name: attrs[column]
            for name, column in SHARE_TARGETS.items()
            if attrs.get(column) is not None
        }
        if self.instance is not None:
            if targets:
                name = next(iter(targets))
                raise serializers.ValidationError(
                    {name: [gettext("This cannot be changed once set.")]}
                )
            return attrs
        if len(targets) != 1:
            raise serializers.ValidationError(
                gettext("Give exactly one of user, group and project.")
            )
        (name, target), *_rest = targets.items()
        if name == "user" and target.pk == self.context["request"].user.pk:
            raise serializers.ValidationError(
                {"user": [gettext("Cannot share with yourself.")]}
            )
        shared = FileShare.objects.filter(
            file=self.context["file"], **{SHARE_TARGETS[name]: target}
        )
        if shared.exists():
            raise serializers.ValidationError(
                {name: [gettext("The file is already shared with them.")]}
            )
        return attrs


# --- lock --------------------------------------------------------------------------


class FileLockSerializer(serializers.Serializer):
    """The editing lock of a file. One past its deadline reads as none."""

    locked_by = serializers.SerializerMethodField()
    locked_at = serializers.SerializerMethodField()
    expires_at = serializers.SerializerMethodField()

    def _held(self, file_obj):
        deadline = file_obj.lock_expires_at
        return (
            file_obj.locked_by_id is not None
            and deadline is not None
            and deadline > timezone.now()
        )

    @extend_schema_field(UserSummarySerializer(allow_null=True))
    def get_locked_by(self, file_obj):
        if not self._held(file_obj):
            return None
        return UserSummarySerializer(file_obj.locked_by).data

    @extend_schema_field(InstantField(allow_null=True))
    def get_locked_at(self, file_obj):
        if not self._held(file_obj):
            return None
        return InstantField().to_representation(file_obj.locked_at)

    @extend_schema_field(InstantField(allow_null=True))
    def get_expires_at(self, file_obj):
        if not self._held(file_obj):
            return None
        return InstantField().to_representation(file_obj.lock_expires_at)


# --- events ------------------------------------------------------------------------


class FileEventSerializer(ApiModelSerializer):
    label = serializers.CharField(source="short_label")
    icon = serializers.CharField()
    actor = UserSummarySerializer(allow_null=True)

    class Meta:
        model = FileEvent
        fields = ["uuid", "action", "label", "icon", "actor", "metadata", "created_at"]
        read_only_fields = fields


# --- image edits -------------------------------------------------------------------


class ImageEditResultSerializer(serializers.Serializer):
    image_edit = serializers.JSONField(
        allow_null=True, help_text="The edit now shown; null back on the original."
    )
    version = serializers.CharField(
        help_text="The token the thumbnail URL carries once drawn with this edit."
    )
    thumbnail_ready = serializers.BooleanField(
        help_text=(
            "Whether that thumbnail is drawn yet; a `files.processing.settled` "
            "event follows otherwise."
        )
    )


class _AIEditRequestSerializer(serializers.Serializer):
    prompt = serializers.CharField(help_text="What to change in the image.")
    file = serializers.FileField(
        required=False,
        help_text=(
            "The image to edit instead of the stored one: the result of a "
            "previous edit, to refine it."
        ),
    )

    def validate_file(self, upload):
        if upload.size > MAX_EDIT_SOURCE_BYTES:
            raise serializers.ValidationError(
                gettext("This image is too large to edit.")
            )
        return upload


class AIEditSerializer(_AIEditRequestSerializer):
    size = serializers.ChoiceField(
        choices=VALID_SIZES,
        required=False,
        help_text="Left out, the one whose proportions are nearest to the image.",
    )


class AIEditPromptSerializer(_AIEditRequestSerializer):
    pass


class AIEditPromptResultSerializer(serializers.Serializer):
    prompt = serializers.CharField(
        help_text="The request, reworded for the image model."
    )


# --- bytes -------------------------------------------------------------------------


class FileSelectionSerializer(UuidsOrQuerySerializer):
    """The nodes of an archive, however many: a batch can be sent in slices,
    an archive cannot. Named one by one, or by the listing that holds them."""

    uuids = serializers.ListField(
        child=serializers.UUIDField(), allow_empty=False, required=False
    )
    query = ListingQuerySerializer(required=False)


class FileBatchSelectionSerializer(UuidsOrQuerySerializer):
    query = ListingQuerySerializer(required=False)


class FileBatchActionSerializer(ActionSerializer):
    shortcut = serializers.CharField(allow_null=True)
    state = serializers.DictField(
        child=serializers.BooleanField(),
        help_text=(
            "Of a toggle, the mark it sets: true once every node of the "
            "selection carries it, so the action would take it off."
        ),
    )


class FileBatchActionsSerializer(serializers.Serializer):
    """What a batch may do to a selection: how many nodes it holds, and the
    actions every one of them takes."""

    count = serializers.IntegerField()
    actions = FileBatchActionSerializer(many=True)


class ThumbnailQuerySerializer(serializers.Serializer):
    size = serializers.ChoiceField(
        choices=THUMBNAIL_SIZES,
        required=False,
        default=THUMBNAIL_SIZES[-1],
        help_text="Longest side in pixels; the largest without it.",
    )


# --- available actions -------------------------------------------------------------

# Keyed by action then by uuid: the keys are data, so no serializer describes
# it. The same dozen actions repeat for every file of a listing, hence a
# catalogue of the distinct ones and, per file, the keys that apply.
FILE_ACTIONS_SCHEMA = {
    "type": "object",
    "properties": {
        "actions": {
            "type": "object",
            "description": (
                "The distinct actions, by key: the action id, suffixed with "
                "`#n` when the same action reads differently for some files "
                "(a toggle whose label follows the file's state)."
            ),
            "additionalProperties": {
                "type": "object",
                "properties": {
                    **{
                        name: {"type": "boolean" if name == "bulk" else "string"}
                        for name in ActionSerializer().fields
                    },
                    "state": {"type": "object"},
                },
                "required": list(ActionSerializer().fields),
            },
        },
        "files": {
            "type": "object",
            "description": (
                "For each uuid asked, the keys of the actions that apply. "
                "Empty for a file the caller cannot reach."
            ),
            "additionalProperties": {"type": "array", "items": {"type": "string"}},
        },
    },
    "required": ["actions", "files"],
}


# --- storage -----------------------------------------------------------------------


class StorageQuerySerializer(serializers.Serializer):
    category = serializers.ChoiceField(
        choices=sorted(CATEGORY_META),
        required=False,
        help_text="Narrows the largest files to one category.",
    )
    q = serializers.CharField(
        required=False,
        max_length=QUERY_MAX_LENGTH,
        help_text=(
            "A fragment of a path: narrows the largest files to those "
            "matching, and the duplicates to the groups with a matching copy."
        ),
    )


class StorageFolderSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    name = serializers.CharField()
    path = serializers.CharField()
    parent = serializers.UUIDField(allow_null=True)
    group = serializers.CharField(allow_null=True)


class StorageCategorySerializer(serializers.Serializer):
    key = serializers.CharField()
    label = serializers.CharField()
    icon = serializers.CharField()
    css_class = serializers.CharField()
    size = serializers.IntegerField()
    count = serializers.IntegerField()
    percent = serializers.FloatField()


class StorageSubfolderSerializer(serializers.Serializer):
    uuid = serializers.UUIDField(
        allow_null=True, help_text="Null for the files sitting in the folder itself."
    )
    name = serializers.CharField()
    icon = serializers.CharField()
    color = serializers.CharField()
    size = serializers.IntegerField()
    count = serializers.IntegerField()
    percent = serializers.FloatField()


class StorageFileSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    name = serializers.CharField()
    path = serializers.CharField()
    size = serializers.IntegerField()
    type = serializers.CharField(allow_null=True)
    category = serializers.CharField(allow_null=True)
    parent = serializers.UUIDField(allow_null=True)
    matches = serializers.BooleanField(help_text="Whether its path holds `q`.")


class StorageCopySerializer(StorageFileSerializer):
    is_kept = serializers.BooleanField(
        help_text="Whether a cleanup of extra copies keeps this one by default."
    )


class StorageDuplicateGroupSerializer(serializers.Serializer):
    content_hash = serializers.CharField()
    size = serializers.IntegerField()
    copies = serializers.IntegerField()
    wasted = serializers.IntegerField()
    files = StorageCopySerializer(many=True)
    omitted = serializers.IntegerField(help_text="Copies left out of `files`.")


class StorageTotalsSerializer(serializers.Serializer):
    size = serializers.IntegerField()
    count = serializers.IntegerField()


class StorageExtraCopiesSerializer(StorageTotalsSerializer):
    groups = serializers.IntegerField(help_text="Groups of identical files.")


class StorageOptimizableSerializer(StorageTotalsSerializer):
    saving = serializers.IntegerField(
        help_text="Bytes a conversion of them would usually save: an estimate."
    )


class StorageCleanupSummarySerializer(serializers.Serializer):
    extra_copies = StorageExtraCopiesSerializer(
        help_text="Every copy of a group of identical files but the oldest."
    )
    optimizable = StorageOptimizableSerializer(
        help_text="The files a conversion makes smaller."
    )


class StorageSerializer(serializers.Serializer):
    """What takes up space in a folder, or in the caller's personal files."""

    folder = StorageFolderSerializer(allow_null=True)
    is_root = serializers.BooleanField()
    total_size = serializers.IntegerField()
    file_count = serializers.IntegerField()
    folder_count = serializers.IntegerField()
    categories = StorageCategorySerializer(many=True)
    subfolders = StorageSubfolderSerializer(many=True)
    largest_files = StorageFileSerializer(many=True)
    largest_files_category = serializers.CharField(allow_null=True)
    query = serializers.CharField(allow_null=True)
    duplicates = StorageDuplicateGroupSerializer(many=True)
    duplicates_truncated = serializers.BooleanField()
    trash = StorageTotalsSerializer(allow_null=True)
    can_clean = serializers.BooleanField(
        help_text="Whether the caller may change what the folder holds."
    )
    cleanup = StorageCleanupSummarySerializer(
        help_text=(
            "What the cleanups an operation takes as `storage` would act on, "
            "over the whole folder."
        )
    )
    quota = serializers.IntegerField(allow_null=True)
    quota_used = serializers.IntegerField(allow_null=True)


# --- sync --------------------------------------------------------------------------


class SyncResultSerializer(serializers.Serializer):
    """What a sync with the storage changed in the folder."""

    files_created = serializers.IntegerField()
    folders_created = serializers.IntegerField()
    files_soft_deleted = serializers.IntegerField()
    folders_soft_deleted = serializers.IntegerField()
    shortcuts_renamed = serializers.IntegerField()
    disk_entries_renamed = serializers.IntegerField()
    renames_followed = serializers.IntegerField()
    error_count = serializers.IntegerField()


# --- graph -------------------------------------------------------------------------

GRAPH_SCOPES = ("mine", "all")


class FileGraphQuerySerializer(serializers.Serializer):
    scope = serializers.ChoiceField(
        choices=GRAPH_SCOPES,
        default="mine",
        help_text="`mine` for the caller's personal files, `all` for every file they can open.",
    )
    type = serializers.CharField(
        required=False, help_text="Keeps the files of this type: `markdown`."
    )
    ancestor = serializers.UUIDField(
        required=False, help_text="A folder: keeps what sits below it."
    )
    exclude_ancestor = serializers.UUIDField(
        required=False, help_text="A folder to leave out, with what sits below it."
    )
    favorite = serializers.BooleanField(required=False, allow_null=True, default=None)
    q = serializers.CharField(required=False, help_text="Text of the name.")
    tag = ValuesField(
        child=serializers.UUIDField(),
        required=False,
        help_text="Keeps the files carrying one of these tags.",
    )
    include_attachments = serializers.BooleanField(
        default=False,
        help_text=(
            "With `type`: adds the files of another type the nodes link to "
            "or embed, when the caller can open them."
        ),
    )


class FileGraphEdgeSerializer(serializers.Serializer):
    source = serializers.UUIDField()
    target = serializers.UUIDField()


class FileGraphSerializer(serializers.Serializer):
    nodes = FileSerializer(many=True)
    edges = FileGraphEdgeSerializer(many=True)


# --- public links ------------------------------------------------------------------


class SharedLinkQuerySerializer(serializers.Serializer):
    file = serializers.UUIDField(
        required=False,
        help_text=(
            "A file below the folder the link opens, or for a download a "
            "folder; the link's own node without it."
        ),
    )


class SharedLinkVerifySerializer(serializers.Serializer):
    password = serializers.CharField(trim_whitespace=False)


class SharedLinkSerializer(serializers.Serializer):
    """What a public link says of itself before anything is read through it."""

    node_type = serializers.ChoiceField(choices=["file", "folder"])
    name = serializers.CharField()
    mode = serializers.ChoiceField(choices=FileShareLink.Mode.choices)
    allows_read = serializers.BooleanField()
    allows_upload = serializers.BooleanField()
    has_password = serializers.BooleanField()
    expires_at = InstantField(
        allow_null=True, help_text="When the link stops opening; null when never."
    )
    created_by_name = serializers.CharField()
    max_file_bytes = serializers.IntegerField(
        allow_null=True, help_text="The largest file it takes; null when it takes none."
    )
    mime_type = serializers.CharField(allow_null=True)
    size = serializers.IntegerField(allow_null=True)
    category = serializers.CharField(allow_null=True)
    is_viewable = serializers.BooleanField(
        help_text="False for a folder, and for a link that only takes files."
    )


class SharedUploadSerializer(serializers.Serializer):
    file = serializers.FileField(allow_empty_file=True)
    node = serializers.UUIDField(
        required=False,
        help_text="A folder below the link's own, on a link that shows its tree.",
    )
