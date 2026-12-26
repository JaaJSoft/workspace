import posixpath
import secrets
import unicodedata

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.storage import storages
from django.core.signals import setting_changed
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Case, F, Q, Value, When
from django.db.models.functions import Concat, Length, Lower, Substr
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver
from django.utils import timezone
from django.utils.functional import LazyObject, empty
from django.utils.translation import gettext_lazy, pgettext_lazy

from workspace.common.text import caseless, fold_text
from workspace.common.uuids import uuid_v7_or_v4

from .storage_layout import live_path, mirrors_tree, new_blob_key

User = get_user_model()


def canonical_name(name):
    """*name* in the form node names are stored in: Unicode NFC.

    macOS writes names decomposed (NFD), Linux and Windows composed, so one
    visible name reaches the app as two different strings - two rows that
    look alike, two storage keys - unless every name is composed on its way
    in.
    """
    return unicodedata.normalize("NFC", name)


def name_forms(name):
    """The strings a lookup of *name* must match: as given, and composed.

    A node named before names were composed can still be stored decomposed,
    and a client on macOS asks for a composed one decomposed.
    """
    return list(dict.fromkeys((name, canonical_name(name))))


class _FilesStorage(LazyObject):
    """``storages["files"]``, looked up when used rather than when imported.

    A FileField calls its storage callable once, when its model is built: a
    plain ``storages["files"]`` would pin that instance for good, and a
    ``STORAGES`` override (a test on object storage) would reach
    ``default_storage`` but never File.content.
    """

    def _setup(self):
        self._wrapped = storages["files"]


_files_storage = _FilesStorage()


@receiver(setting_changed)
def _forget_files_storage(*, setting, **kwargs):
    if setting == "STORAGES":
        _files_storage._wrapped = empty


def files_storage():
    """The storage holding File.content (the "files" alias in STORAGES).

    A save goes under the name it was given, unlike ``default_storage``:
    where the layout mirrors the tree a blob's name is its node's tree path,
    and a new version is saved over the previous one rather than beside it.
    """
    return _files_storage


def file_upload_path(instance, filename):
    """The key a new blob of *instance* named *filename* gets.

    The FileField's ``upload_to``. Where the layout mirrors the tree, the live
    directory of the node: the services pass the node's own name, so a blob's
    key is its node's ``live_path``. A key of its own everywhere else.
    """
    if not mirrors_tree():
        return new_blob_key()
    return posixpath.join(posixpath.dirname(live_path(instance)), filename)


class CaselessKeyField(models.CharField):
    """``caseless()`` of the *source* field, recomputed by every write of it.

    In ``pre_save``, so ``bulk_create`` fills it too. A ``save()`` naming its
    ``update_fields`` has to list this field next to its source.
    """

    def __init__(self, *args, source, **kwargs):
        self.source = source
        kwargs["editable"] = False
        super().__init__(*args, **kwargs)

    def deconstruct(self):
        name, path, args, kwargs = super().deconstruct()
        kwargs["source"] = self.source
        del kwargs["editable"]
        return name, path, args, kwargs

    def fold(self, value):
        return caseless(value)

    def pre_save(self, model_instance, add):
        value = self.fold(getattr(model_instance, self.source))
        setattr(model_instance, self.attname, value)
        return value


class FoldedKeyField(CaselessKeyField):
    """``fold_text()`` of the *source* field: what a listing sorts names by.

    Case and accents left out, so "Éric" sorts next to "eric" on SQLite too,
    where ``Lower()`` folds ASCII only. Cut at ``max_length``, which a sort
    key can afford: the listing breaks its ties on the primary key.
    """

    def fold(self, value):
        return fold_text(value)[: self.max_length]


# The files and notes activity feeds split the file event stream on these two
# conditions. The File recent-event indexes are partial on exactly them, so a
# feed query only reads its index when it filters with the same Q.
FILE_FEED_Q = Q(node_type="file") & ~Q(mime_type="text/markdown")
NOTE_FEED_Q = Q(node_type="file", mime_type="text/markdown")


def tree_q(owner_id, group_id):
    """Rows of one tree: a group's, or a user's personal one.

    ``path`` and names are only unique within a tree, so every path-prefix
    or sibling query needs this next to it or it reaches into other trees.
    A group's rows each carry their creator as ``owner``, so a group tree is
    never narrowed by owner. Works on any model with ``owner`` and ``group``.
    """
    if group_id:
        return Q(group_id=group_id)
    return Q(owner_id=owner_id, group__isnull=True)


class FileQuerySet(models.QuerySet):
    def name_ordered(self, *prefix_fields):
        """Sort by name case-insensitively, with optional leading fields.

        Usage:
            qs.name_ordered()                    # ORDER BY LOWER(name)
            qs.name_ordered('-node_type')         # ORDER BY node_type DESC, LOWER(name)
            qs.name_ordered('-deleted_at')        # ORDER BY deleted_at DESC, LOWER(name)
        """
        return self.order_by(*prefix_fields, Lower("name"))

    def folders_first(self):
        """Folders, then everything else, each set by name.

        Not ``-node_type``: shortcut sorts after folder in that order, and a
        shortcut belongs with the files, whatever it opens.
        """
        return self.order_by(
            Case(When(node_type=File.NodeType.FOLDER, then=Value(0)), default=Value(1)),
            Lower("name"),
        )

    def alive(self):
        """Rows not in the trash."""
        return self.filter(deleted_at__isnull=True)

    def with_blob(self):
        """File nodes that hold a blob in storage."""
        # Both exclusions are needed: Django renders exclude(content="") as
        # NOT (content = '' AND content IS NOT NULL), which keeps NULL rows.
        return (
            self.filter(node_type=File.NodeType.FILE)
            .exclude(content="")
            .exclude(content__isnull=True)
        )


class File(models.Model):
    """Model representing a file or folder in a tree structure."""

    class NodeType(models.TextChoices):
        FILE = "file", "File"
        FOLDER = "folder", "Folder"
        SHORTCUT = "shortcut", "Shortcut"

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    name = models.CharField(max_length=255)
    # What the live name constraints compare: the database's own lower()
    # folds ASCII only on SQLite, and never sees two encodings of one accent
    # as one name.
    name_key = CaselessKeyField(max_length=1024, source="name")
    sort_name = FoldedKeyField(max_length=1024, source="name")
    node_type = models.CharField(max_length=10, choices=NodeType.choices)
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="children"
    )
    # What a shortcut opens (services/shortcuts.py). Never followed on the
    # server: every endpoint acts on the node it was given, so a shortcut
    # grants no access to its target - the client opens the target by its own
    # uuid, under the viewer's own permission on it. Purging the target purges
    # its shortcuts, wherever they live.
    shortcut_target = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="shortcuts",
    )

    # File-specific fields
    content = models.FileField(
        upload_to=file_upload_path,
        storage=files_storage,
        null=True,
        blank=True,
        max_length=1024,
    )
    size = models.BigIntegerField(null=True, blank=True, help_text="File size in bytes")
    mime_type = models.CharField(max_length=100, null=True, blank=True, db_index=True)
    type = models.CharField(max_length=50, default="unknown", db_index=True)
    category = models.CharField(max_length=20, default="unknown", db_index=True)
    # Pinned viewer slug. Empty means "derive from the content type", which is
    # the common case. Set when the content type alone cannot tell which
    # renderer applies, e.g. an audio-only MP4 container.
    viewer = models.CharField(max_length=32, blank=True, default="")
    # SHA-256 hex digest of the blob, refreshed on every content write. Empty
    # for folders, and for rows registered before the hash existed until the
    # hourly catch-up hashes them (services/content_hash.py). Rows never share
    # a blob on the strength of it.
    content_hash = models.CharField(
        max_length=64, blank=True, default="", db_index=True
    )

    has_thumbnail = models.BooleanField(default=False)
    # Rotation and crop shown in place of the raw image, the blob untouched
    # (services/image_edits.py). Null when unedited; a content write clears it.
    image_edit = models.JSONField(null=True, blank=True)
    # Bumped by every write that changes what the thumbnail shows (the bytes,
    # the edit): a thumbnail drawn from an older revision is never flagged.
    thumbnail_revision = models.PositiveIntegerField(default=0)

    class ProcessingStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        READY = "ready", "Ready"

    # Where the upload pipeline (services/processors.py) stands on the bytes the
    # row holds now. Written in the same UPDATE as the content, so it costs the
    # upload path no query. Quarantine is not a value here: it is a policy
    # decision derived from the scan verdict (see effective_processing_status).
    processing_status = models.CharField(
        max_length=16,
        choices=ProcessingStatus.choices,
        default=ProcessingStatus.READY,
    )

    # Key the SQLite full-text index is built on (see DerivedFulltextIndex).
    # FTS5 rowids are integers and the index cannot be rebuilt from the
    # database, so it cannot ride on the implicit rowid: Django rebuilds this
    # table on any AddField and SQLite reassigns those. Derived from the uuid
    # by the indexing task, unused on PostgreSQL.
    fts_rowid = models.BigIntegerField(
        null=True, blank=True, unique=True, editable=False
    )

    # Folder customization
    icon = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        help_text="Custom Lucide icon name for folders (e.g., 'briefcase', 'heart')",
    )
    color = models.CharField(
        max_length=30,
        null=True,
        blank=True,
        help_text="Custom color class for folder icon (e.g., 'text-error', 'text-success')",
    )

    path = models.TextField(
        blank=True, editable=False, help_text="Full path from root to this node."
    )

    # Metadata
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="files")
    group = models.ForeignKey(
        "auth.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="group_files",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # created_at of the newest FileEvent on this row, kept by FileEvent.save.
    last_event_at = models.DateTimeField(null=True, blank=True, editable=False)
    # Same, among events not by the owner (system events included): ranks the
    # owner's files in a feed that hides the owner's own events.
    last_foreign_event_at = models.DateTimeField(null=True, blank=True, editable=False)

    # Locking
    locked_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="locked_files",
    )
    locked_at = models.DateTimeField(null=True, blank=True)
    lock_expires_at = models.DateTimeField(null=True, blank=True)
    # Session token of the current lock. Protocols that identify their locks
    # by an opaque token (WOPI today; WebDAV-style tokens fit too, up to the
    # 1024 chars the WOPI spec allows) store it here; the in-app editor
    # heartbeat locks without one and leaves it empty.
    lock_token = models.CharField(max_length=1024, blank=True, default="")

    objects = FileQuerySet.as_manager()

    class Meta:
        ordering = ["node_type", Lower("name")]
        indexes = [
            models.Index(fields=["parent", "node_type"]),
            models.Index(fields=["owner", "created_at"]),
            models.Index(fields=["owner", "deleted_at"], name="file_owner_del_idx"),
            models.Index(fields=["group", "deleted_at"], name="file_group_del_idx"),
            # Held by the locked files alone: what the sweep of the locks past
            # their deadline reads every minute.
            models.Index(
                fields=["lock_expires_at"],
                condition=Q(lock_expires_at__isnull=False),
                name="file_lock_deadline",
            ),
            # `size` is a key column of the three indexes below, not INCLUDE
            # (which SQLite ignores): SUM(size) reads the index alone on both.
            models.Index(
                fields=["owner", "deleted_at", "node_type", "size"],
                name="file_owner_del_type_size",
            ),
            # Serves quota.personal_usage: SUM(size) over one owner's live and
            # trashed personal files. Partial on `group IS NULL` because the
            # bucket excludes group files; `group`, always NULL here, is in
            # the key because SQLite only reads columns an index holds.
            models.Index(
                fields=["owner", "node_type", "size", "group"],
                condition=Q(group__isnull=True),
                name="file_personal_usage",
            ),
            # Same, for quota.group_usage.
            models.Index(
                fields=["group", "node_type", "size"],
                condition=Q(group__isnull=False),
                name="file_group_usage",
            ),
            models.Index(
                fields=["parent", "deleted_at", "name"], name="file_parent_del_name"
            ),
            # Serve the activity feeds (services.events.recent_feed_events):
            # each access arm reads its newest-event files in index order and
            # stops at the limit. One pair per feed, so a notes feed never
            # walks past thousands of photos to find its few notes.
            models.Index(
                fields=["owner", "-last_event_at"],
                condition=FILE_FEED_Q & Q(last_event_at__isnull=False),
                name="file_owner_recent_file",
            ),
            models.Index(
                fields=["owner", "-last_event_at"],
                condition=NOTE_FEED_Q & Q(last_event_at__isnull=False),
                name="file_owner_recent_note",
            ),
            models.Index(
                fields=["owner", "-last_foreign_event_at"],
                condition=FILE_FEED_Q & Q(last_foreign_event_at__isnull=False),
                name="file_owner_foreign_file",
            ),
            models.Index(
                fields=["owner", "-last_foreign_event_at"],
                condition=NOTE_FEED_Q & Q(last_foreign_event_at__isnull=False),
                name="file_owner_foreign_note",
            ),
            models.Index(
                fields=["group", "-last_event_at"],
                condition=FILE_FEED_Q
                & Q(group__isnull=False, last_event_at__isnull=False),
                name="file_group_recent_file",
            ),
            models.Index(
                fields=["group", "-last_event_at"],
                condition=NOTE_FEED_Q
                & Q(group__isnull=False, last_event_at__isnull=False),
                name="file_group_recent_note",
            ),
            # Serves the "Recent" views: filter (owner, deleted_at IS NULL)
            # then ORDER BY updated_at DESC, LOWER(name) with a small LIMIT.
            # The full ORDER BY is in the index (including the tiebreak
            # expression) so SQLite can early-exit at the limit instead of
            # sorting every live file the user owns; the API variant that
            # orders by updated_at alone is served by the same prefix.
            models.Index(
                F("owner"),
                F("deleted_at"),
                F("updated_at").desc(),
                Lower("name"),
                name="file_owner_del_recent",
            ),
            # `text_pattern_ops` makes this index usable for `path__startswith`
            # under non-C UTF-8 collations (PostgreSQL). Silently ignored on SQLite,
            # which falls back to a regular B-tree (also usable for prefix LIKE).
            models.Index(
                fields=["path"],
                name="file_path_idx",
                opclasses=["text_pattern_ops"],
            ),
            # Partial index for the thumbnail backfill scan: only the few
            # un-thumbnailed live files, so the periodic query never scans the
            # whole table.
            models.Index(
                fields=["type"],
                # node_type matches the backfill query (files only, never
                # folders, which would otherwise bloat the partial index).
                condition=Q(
                    has_thumbnail=False,
                    deleted_at__isnull=True,
                    node_type="file",  # File.NodeType.FILE
                ),
                name="file_thumb_pending_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    (
                        models.Q(node_type="folder")
                        & (models.Q(content__isnull=True) | models.Q(content=""))
                    )
                    | models.Q(node_type="file")
                    | models.Q(node_type="shortcut")
                ),
                name="folder_has_no_content",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        node_type="shortcut",
                        shortcut_target__isnull=False,
                    )
                    & (models.Q(content__isnull=True) | models.Q(content=""))
                )
                | (
                    ~models.Q(node_type="shortcut")
                    & models.Q(shortcut_target__isnull=True)
                ),
                name="shortcut_has_target_and_no_content",
            ),
            models.UniqueConstraint(
                fields=["group"],
                condition=models.Q(
                    group__isnull=False,
                    parent__isnull=True,
                    deleted_at__isnull=True,
                ),
                name="unique_group_root_folder",
            ),
            # One live node per name and folder, caselessly, scoped like
            # services.names.sibling_nodes. Where the storage mirrors the
            # tree a file's blob path derives from its name, so this is also
            # what keeps two live files off one blob. The INSERT is the lock
            # that a check-then-save cannot be:
            # two creates racing for the same free name both pass the check.
            # Roots need their own constraint because a NULL parent never
            # collides in a unique index.
            models.UniqueConstraint(
                fields=["parent", "group", "name_key"],
                condition=Q(
                    parent__isnull=False,
                    group__isnull=False,
                    deleted_at__isnull=True,
                ),
                name="file_unique_live_group_name",
            ),
            models.UniqueConstraint(
                fields=["parent", "owner", "name_key"],
                condition=Q(
                    parent__isnull=False,
                    group__isnull=True,
                    deleted_at__isnull=True,
                ),
                name="file_unique_live_personal_name",
            ),
            models.UniqueConstraint(
                fields=["owner", "name_key"],
                condition=Q(
                    parent__isnull=True,
                    group__isnull=True,
                    deleted_at__isnull=True,
                ),
                name="file_unique_live_root_name",
            ),
            # Across groups: every group's root folder is a directory of the
            # one ``files/groups``, and a folder of WebDAV's ``/Groups``.
            models.UniqueConstraint(
                fields=["name_key"],
                condition=Q(
                    parent__isnull=True,
                    group__isnull=False,
                    deleted_at__isnull=True,
                ),
                name="file_unique_live_group_root_name",
            ),
        ]

    # The constraints above, which services.names turns into a name clash.
    LIVE_NAME_CONSTRAINTS = (
        "file_unique_live_group_name",
        "file_unique_live_personal_name",
        "file_unique_live_root_name",
        "file_unique_live_group_root_name",
    )
    # How SQLite reports them: by their columns rather than by name, and
    # name_key is in no other index.
    LIVE_NAME_CLASH_MARKERS = ("files_file.name_key",)

    def __str__(self):
        return f"{self.get_node_type_display()}: {self.name}"

    def save(self, *args, **kwargs):
        if "/" in self.name:
            raise ValueError("File and folder names must not contain '/'.")
        # '.'/'..' would resolve to a parent directory in every storage path
        # built from ``path``, letting a rename or delete escape the node's
        # own directory.
        if self.name in (".", ".."):
            raise ValueError("File and folder names must not be '.' or '..'.")

        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            # Read twice below: an iterator would arrive empty the second time.
            update_fields = set(update_fields)
            kwargs["update_fields"] = update_fields
        if (
            update_fields is not None
            and self.path
            # The blob key of a content write is built from the path.
            and not {"name", "parent", "parent_id", "content"} & update_fields
        ):
            # The path derives from the name and the parent alone.
            super().save(*args, **kwargs)
            return

        old_data = None
        if self.pk:
            old_data = (
                File.objects.filter(pk=self.pk)
                .values("name", "parent_id", "path", "owner_id", "group_id")
                .first()
            )
        # The storage reads a backslash as a separator, which would put the
        # blob in a sibling folder, over another file's. Only checked when the
        # name is set: rows from before the rule keep theirs.
        if "\\" in self.name and (old_data is None or old_data["name"] != self.name):
            raise ValueError("File and folder names must not contain a backslash.")

        new_path = self._build_path_for(self.name, self.parent_id)
        self.path = new_path

        if update_fields is not None:
            update_fields = set(update_fields) | {"path"}
            if "name" in update_fields:
                update_fields |= {"name_key", "sort_name"}
            kwargs["update_fields"] = update_fields

        if old_data:
            old_path = old_data.get("path")
            if not old_path:
                old_path = self._build_path_for(old_data["name"], old_data["parent_id"])
            if old_path and old_path != new_path:
                with transaction.atomic():
                    super().save(*args, **kwargs)
                    # The descendants still carry the namespace this node
                    # had before the save; a move switches it afterwards.
                    self._update_descendant_paths(
                        old_path,
                        new_path,
                        tree_q(old_data["owner_id"], old_data["group_id"]),
                        self.pk,
                    )
                return

        super().save(*args, **kwargs)

    def clean(self):
        # The one shortcut rule no constraint can state, since it spans two
        # rows. services.shortcuts never writes a chain; this keeps a form
        # (the admin) from writing one either.
        super().clean()
        target = self.shortcut_target if self.shortcut_target_id else None
        if self.node_type == self.NodeType.SHORTCUT and target is not None:
            if target.pk == self.pk or target.node_type == self.NodeType.SHORTCUT:
                raise ValidationError(
                    {
                        "shortcut_target": gettext_lazy(
                            "A shortcut opens a file or a folder."
                        )
                    }
                )

    @classmethod
    def _update_descendant_paths(cls, old_path, new_path, namespace, folder_pk):
        start_pos = len(old_path) + 2
        cls.objects.filter(cls._rows_below(old_path, namespace, folder_pk)).update(
            path=Concat(Value(f"{new_path}/"), Substr("path", start_pos))
        )

    @classmethod
    def _rows_below(cls, path, namespace, folder_pk):
        """The rows below the folder *folder_pk*, at *path* in *namespace*.

        Matched by path, less the subtrees of the tree's other folders at
        that path: a trashed folder keeps its path, and only live names are
        unique, so the tree can hold the same path more than once.
        """
        below = namespace & Q(path__startswith=f"{path}/")
        # A prefix and a length, not an equality: on SQLite the prefix match
        # ignores ASCII case, and so must this.
        namesakes = list(
            cls.objects.filter(
                namespace, node_type=cls.NodeType.FOLDER, path__startswith=path
            )
            .alias(path_length=Length("path"))
            .filter(path_length=len(path))
            .exclude(pk=folder_pk)
            .values_list("pk", flat=True)
        )
        if namesakes:
            below &= ~Q(pk__in=cls._pks_below(namesakes))
        return below

    @classmethod
    def _pks_below(cls, folder_pks):
        """Every row below *folder_pks*, through the parent links."""
        found = []
        frontier = list(folder_pks)
        while frontier:
            frontier = list(
                cls.objects.filter(parent_id__in=frontier).values_list("pk", flat=True)
            )
            found.extend(frontier)
        return found

    @classmethod
    def _build_path_for(cls, name, parent_id):
        if parent_id:
            parent_path = cls.objects.values_list("path", flat=True).get(pk=parent_id)
            return f"{parent_path}/{name}"
        return name

    def get_path(self):
        """Return the full path from root to this node."""
        if self.path:
            return self.path
        if self.parent_id:
            return f"{self.parent.get_path()}/{self.name}"
        return self.name

    def is_folder(self):
        return self.node_type == self.NodeType.FOLDER

    def is_file(self):
        return self.node_type == self.NodeType.FILE

    def is_viewable(self):
        from workspace.files.services.filetype import is_viewable, label_from_mime

        if self.node_type != self.NodeType.FILE:
            return False
        label = (
            self.type
            if self.type and self.type != "unknown"
            else label_from_mime(self.mime_type or "")
        )
        return is_viewable(label, self.name or "")

    def is_quarantined(self):
        """True when the malware policy currently denies access to this file.

        Reads ``self.scan``; listing querysets apply ``policy.with_scan`` so
        the template loop does not issue one query per row.
        """
        from workspace.files.services.scanning.policy import is_blocked

        return is_blocked(self)

    def effective_processing_status(self):
        """``processing_status``, or ``"quarantined"`` when the policy blocks the file.

        Reads ``self.scan`` like is_quarantined.
        """
        if self.is_quarantined():
            return "quarantined"
        return self.processing_status

    def is_processing(self):
        """True while the upload pipeline has not settled the file's current bytes."""
        return self.effective_processing_status() in (
            self.ProcessingStatus.PENDING,
            self.ProcessingStatus.PROCESSING,
        )

    def version_tag(self):
        """This version's entity tag, unquoted: the HTTP API and WebDAV share it."""
        return f"{self.uuid}-{self.updated_at.timestamp()}"

    def is_locked(self):
        """Return True if this file has an active (non-expired) lock."""
        if self.locked_by_id is None:
            return False
        return self.lock_expires_at and self.lock_expires_at > timezone.now()

    def _descendant_filter(self, *, include_self=True):
        """This node's subtree, within its own tree only.

        Runs a query when built: the folders of the tree that share the
        node's path (``_rows_below``).
        """
        own = models.Q(pk=self.pk)
        path = self.path
        if self.node_type != self.NodeType.FOLDER or not path:
            return own if include_self else models.Q(pk__in=())
        below = self._rows_below(path, tree_q(self.owner_id, self.group_id), self.pk)
        return own | below if include_self else below


class FileFavorite(models.Model):
    """User favorites for files or folders."""

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="file_favorites",
    )
    file = models.ForeignKey(
        File,
        on_delete=models.CASCADE,
        related_name="favorites",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "file"],
                name="unique_file_favorite",
            ),
        ]
        indexes = [
            models.Index(fields=["owner", "created_at"], name="file_fav_owner_created"),
        ]

    def __str__(self):
        return f"{self.owner} -> {self.file}"


class FileShareQuerySet(models.QuerySet):
    def reaching(self, user):
        """Shares that grant *user* access: addressed to them, to a group they
        belong to or to a project they can open. A new target kind adds one
        more disjunct here."""
        from workspace.projects.queries import user_project_ids

        return self.filter(
            models.Q(shared_with=user)
            | models.Q(shared_with_group__in=user.groups.all())
            | models.Q(shared_with_project__in=user_project_ids(user))
        )


class FileShare(models.Model):
    """Share a file with a user, an ``auth.Group`` or a project.

    Exactly one target column is set. A group or project share is resolved
    at read time through the viewer's membership, so joining or leaving
    needs no row change.
    """

    class Permission(models.TextChoices):
        READ_ONLY = "ro", "Read only"
        READ_WRITE = "rw", "Read & write"

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    file = models.ForeignKey(
        File,
        on_delete=models.CASCADE,
        related_name="shares",
    )
    shared_by = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="shared_files",
    )
    shared_with = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="received_shares",
        null=True,
        blank=True,
    )
    shared_with_group = models.ForeignKey(
        "auth.Group",
        on_delete=models.CASCADE,
        related_name="received_file_shares",
        null=True,
        blank=True,
    )
    shared_with_project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        related_name="received_file_shares",
        null=True,
        blank=True,
    )
    permission = models.CharField(
        max_length=2,
        choices=Permission.choices,
        default=Permission.READ_ONLY,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = FileShareQuerySet.as_manager()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        shared_with__isnull=False,
                        shared_with_group__isnull=True,
                        shared_with_project__isnull=True,
                    )
                    | models.Q(
                        shared_with__isnull=True,
                        shared_with_group__isnull=False,
                        shared_with_project__isnull=True,
                    )
                    | models.Q(
                        shared_with__isnull=True,
                        shared_with_group__isnull=True,
                        shared_with_project__isnull=False,
                    )
                ),
                name="file_share_one_target",
            ),
            models.UniqueConstraint(
                fields=["file", "shared_with"],
                condition=models.Q(shared_with__isnull=False),
                name="unique_file_share_user",
            ),
            models.UniqueConstraint(
                fields=["file", "shared_with_group"],
                condition=models.Q(shared_with_group__isnull=False),
                name="unique_file_share_group",
            ),
            models.UniqueConstraint(
                fields=["file", "shared_with_project"],
                condition=models.Q(shared_with_project__isnull=False),
                name="unique_file_share_project",
            ),
        ]
        indexes = [
            models.Index(
                fields=["shared_with", "created_at"], name="file_share_recv_idx"
            ),
            models.Index(
                fields=["shared_with_group", "created_at"],
                name="file_share_recv_group_idx",
            ),
            models.Index(
                fields=["shared_with_project", "created_at"],
                name="file_share_recv_project_idx",
            ),
            models.Index(
                fields=["shared_by", "created_at"], name="file_share_sent_idx"
            ),
        ]

    def __str__(self):
        return f"{self.shared_by} -> {self.target}: {self.file}"

    @property
    def target(self):
        """The user, group or project this share is addressed to."""
        return self.shared_with or self.shared_with_group or self.shared_with_project


class FileComment(models.Model):
    """User comment on a file or folder."""

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    file = models.ForeignKey(
        File,
        on_delete=models.CASCADE,
        related_name="comments",
    )
    author = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="file_comments",
    )
    body = models.TextField()
    edited_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(
                fields=["file", "created_at"], name="file_comment_file_created"
            ),
            models.Index(fields=["deleted_at"], name="file_comment_deleted_at"),
        ]

    def __str__(self):
        return f"{self.author} on {self.file} ({self.created_at})"


class PinnedFolder(models.Model):
    """User-pinned folders for quick sidebar access."""

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    owner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="pinned_folders",
    )
    folder = models.ForeignKey(
        File,
        on_delete=models.CASCADE,
        related_name="pins",
        limit_choices_to={"node_type": "folder"},
    )
    position = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "folder"],
                name="unique_pinned_folder",
            ),
        ]
        ordering = ["position", "created_at"]
        indexes = [
            models.Index(fields=["owner", "position"], name="pinned_owner_pos"),
        ]

    def __str__(self):
        return f"{self.owner} -> {self.folder}"


@receiver(pre_delete, sender=File)
def delete_file_on_delete(sender, instance, **kwargs):
    """Remove the physical file or folder when a File row is deleted.

    A pre_delete signal (rather than an override of ``delete``) so the disk
    cleanup also runs on queryset and cascade deletes.
    """
    # Imported lazily: the services package imports this module.
    from workspace.files.services.storage_ops import delete_node_storage

    delete_node_storage(instance)


@receiver(pre_delete, sender=File)
def unindex_file_on_delete(sender, instance, **kwargs):
    """Drop the file's search document before its row goes away.

    pre_delete rather than post_delete: on SQLite the contentless FTS5 table
    is keyed on the base row's rowid, which is only resolvable while the row
    still exists. Runs on queryset and cascade deletes for the same reason as
    the storage cleanup above.
    """
    from workspace.files.services.search_index import unindex_file

    unindex_file(instance)


@receiver(post_delete, sender=File)
def uncharge_file_on_delete(sender, instance, **kwargs):
    """Take a deleted file's bytes off its bucket's counter.

    A receiver for the same reason as the storage cleanup: queryset and
    cascade deletes go through it too, inside the deletion's transaction.
    """
    if instance.node_type == File.NodeType.FILE and instance.size:
        from workspace.files.services.bucket_usage import charge_row

        charge_row(instance.owner_id, instance.group_id, -instance.size)


@receiver(pre_delete, sender="auth.Group")
def hand_group_bytes_to_owners(sender, instance, **kwargs):
    """Charge the owners for the rows a deleted group leaves them.

    ``File.group`` is SET_NULL, so every row of the group, trashed by the
    receiver below, lands in its owner's personal bucket.
    """
    from workspace.files.services.bucket_usage import release_group

    release_group(instance)


@receiver(pre_delete, sender="auth.Group")
def soft_delete_group_files(sender, instance, **kwargs):
    """Trash all files belonging to this group before it is deleted."""
    # Imported lazily: the services package imports this module.
    from workspace.files.services.trash import trash_group_files

    trash_group_files(instance)


def _generate_share_link_token():
    return secrets.token_urlsafe(24)


class FileShareLink(models.Model):
    """A public share link for a file or folder, allowing unauthenticated access."""

    class Mode(models.TextChoices):
        READ = "read", gettext_lazy("Read only")
        DROP = "drop", gettext_lazy("Upload only")
        BOTH = "both", gettext_lazy("Read and upload")

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="share_links")
    created_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    token = models.CharField(
        max_length=44, unique=True, default=_generate_share_link_token
    )
    password = models.CharField(max_length=128, blank=True, default="")
    expires_at = models.DateTimeField(null=True, blank=True)
    mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.READ)
    # Owner-set caps on the anonymous write path. Null defers to the global
    # ceilings, which are the real bound: no configuration leaves an
    # unauthenticated upload unlimited.
    max_file_bytes = models.PositiveBigIntegerField(null=True, blank=True)
    max_file_count = models.PositiveIntegerField(null=True, blank=True)
    # Reserved before each upload and released on failure, so the count cap
    # holds under concurrent anonymous requests.
    upload_count = models.PositiveIntegerField(default=0)
    notified_upload_count = models.PositiveIntegerField(default=0)
    view_count = models.PositiveIntegerField(default=0)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"ShareLink({self.token[:8]}... -> {self.file.name})"

    @property
    def is_expired(self):
        if self.expires_at is None:
            return False
        from django.utils import timezone

        return self.expires_at <= timezone.now()

    @property
    def has_password(self):
        return bool(self.password)

    @property
    def allows_read(self):
        return self.mode in (self.Mode.READ, self.Mode.BOTH)

    @property
    def allows_upload(self):
        return self.mode in (self.Mode.DROP, self.Mode.BOTH)


class Tag(models.Model):
    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name="tags")
    name = models.CharField(max_length=100)
    icon = models.CharField(max_length=50, blank=True, default="")
    # A CSS color (the picker offers a fixed hex palette, shared with
    # projects labels). Empty renders the neutral chip.
    color = models.CharField(max_length=20, blank=True, default="")
    # Pinned to the Files and Notes sidebars; the other tags live in the manager.
    is_favorite = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = [Lower("name")]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "name"], name="unique_tag_per_user"
            ),
        ]
        indexes = [
            models.Index(fields=["owner", "name"]),
        ]

    def __str__(self):
        return self.name


class FileTag(models.Model):
    class Source(models.TextChoices):
        MANUAL = "manual", "Manual"
        # Placed by the photo library from what the picture shows: never an
        # example the library learns a tag from.
        AUTO = "auto", "Automatic"

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="file_tags")
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="file_tags")
    source = models.CharField(
        max_length=10, choices=Source.choices, default=Source.MANUAL
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["file", "tag"], name="unique_file_tag"),
        ]
        indexes = [
            models.Index(fields=["file", "tag"]),
        ]

    def __str__(self):
        return f"{self.file.name} - {self.tag.name}"


class FileEvent(models.Model):
    """Audit log entry for non-read operations performed on a file or folder."""

    class Action(models.TextChoices):
        CREATED = "created", pgettext_lazy("file event", "Created")
        RENAMED = "renamed", gettext_lazy("Renamed")
        MOVED = "moved", gettext_lazy("Moved")
        CONTENT_REPLACED = "content_replaced", gettext_lazy("Updated")
        DELETED = "deleted", gettext_lazy("Trashed")
        RESTORED = "restored", gettext_lazy("Restored")
        SHARED = "shared", gettext_lazy("Shared")
        SHARE_PERMISSION_CHANGED = (
            "share_permission_changed",
            gettext_lazy("Permission changed"),
        )
        UNSHARED = "unshared", gettext_lazy("Unshared")
        LINK_CREATED = "link_created", gettext_lazy("Link created")
        LINK_REVOKED = "link_revoked", gettext_lazy("Link revoked")
        LINK_UPLOAD = "link_upload", gettext_lazy("Uploaded via link")

    # Single source of truth for the per-action presentation metadata
    # (Lucide icon + category used for grouping in the filter dropdown).
    _ACTION_METADATA = {
        Action.CREATED: ("plus-circle", "Lifecycle"),
        Action.DELETED: ("trash-2", "Lifecycle"),
        Action.RESTORED: ("rotate-ccw", "Lifecycle"),
        Action.RENAMED: ("pencil", "Edits"),
        Action.MOVED: ("move", "Edits"),
        Action.CONTENT_REPLACED: ("upload", "Edits"),
        Action.SHARED: ("user-plus", "Sharing"),
        Action.SHARE_PERMISSION_CHANGED: ("shield", "Sharing"),
        Action.UNSHARED: ("user-minus", "Sharing"),
        Action.LINK_CREATED: ("link", "Sharing"),
        Action.LINK_REVOKED: ("unlink", "Sharing"),
        Action.LINK_UPLOAD: ("upload-cloud", "Sharing"),
    }

    # Display order for the action-filter dropdown's optgroups.
    _CATEGORY_ORDER = ["Lifecycle", "Edits", "Sharing"]
    _CATEGORY_LABELS = {
        "Lifecycle": gettext_lazy("Lifecycle"),
        "Edits": gettext_lazy("Edits"),
        "Sharing": gettext_lazy("Sharing"),
    }

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    # Served by file_event_file_created, which starts with it.
    file = models.ForeignKey(
        File, on_delete=models.CASCADE, related_name="events", db_index=False
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="file_events",
        help_text="User who performed the action. Null for system actions.",
    )
    action = models.CharField(max_length=32, choices=Action.choices, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["file", "-created_at"], name="file_event_file_created"
            ),
        ]

    def __str__(self):
        return (
            f"{self.action} on {self.file_id} by {self.actor_id} at {self.created_at}"
        )

    def save(self, *args, **kwargs):
        # The activity feeds find events through File.last_event_at and
        # last_foreign_event_at, so an event saved without its bump would
        # never surface. bulk_create skips this: set the columns by hand there.
        # A value newer than the real newest event (a backdated event) only
        # costs the feed a wider read; an older one hides events.
        if not self._state.adding:
            super().save(*args, **kwargs)
            return
        with transaction.atomic(using=kwargs.get("using")):
            super().save(*args, **kwargs)
            self._stamp_file()

    def renew(self):
        """Move the event to now: a repeat of it, folded into this row."""
        self.created_at = timezone.now()
        with transaction.atomic(using=self._state.db):
            super().save(update_fields=["created_at"])
            self._stamp_file()

    def _stamp_file(self):
        """Bring the file's recency columns up to this event's time."""
        row = File.objects.using(self._state.db).filter(pk=self.file_id)
        at = self.created_at
        row.filter(Q(last_event_at__isnull=True) | Q(last_event_at__lt=at)).update(
            last_event_at=at
        )
        if self.actor_id is not None:
            row = row.exclude(owner_id=self.actor_id)
        row.filter(
            Q(last_foreign_event_at__isnull=True) | Q(last_foreign_event_at__lt=at)
        ).update(last_foreign_event_at=at)
        if FileEvent.file.is_cached(self):
            # A later full save() of that instance must not write the old values back.
            file = self.file
            if file.last_event_at is None or file.last_event_at < at:
                file.last_event_at = at
            foreign = self.actor_id is None or self.actor_id != file.owner_id
            if foreign and (
                file.last_foreign_event_at is None or file.last_foreign_event_at < at
            ):
                file.last_foreign_event_at = at

    @property
    def icon(self):
        """Lucide icon name for this event's action."""
        return self._ACTION_METADATA.get(self.action, ("activity", "Other"))[0]

    @property
    def short_label(self):
        """Noun-form label (matches the Action.choices display label)."""
        return self.get_action_display()

    @classmethod
    def grouped_actions(cls, only=None):
        """Return ``[(category, [(value, label), ...]), ...]`` for the dropdown.

        ``only`` restricts the result to a subset of action values - typically
        the distinct actions present on a given file, so the dropdown only
        offers filters that will yield matches.
        """
        only_set = set(only) if only is not None else None
        groups: dict[str, list[tuple[str, str]]] = {}
        for value, label in cls.Action.choices:
            if only_set is not None and value not in only_set:
                continue
            _icon, category = cls._ACTION_METADATA.get(value, ("activity", "Other"))
            groups.setdefault(category, []).append((value, label))
        return [
            (cls._CATEGORY_LABELS[cat], groups[cat])
            for cat in cls._CATEGORY_ORDER
            if cat in groups
        ]


class FileLink(models.Model):
    """A content reference (link) from one file to another - a graph edge.

    Generic: any file may reference any file. Today only the markdown extractor
    (services/links.py) populates it, from a note's links
    (``[Title](/notes?file=UUID)``) and embeds
    (``![name](/api/v1/files/UUID/content)``) alike: the edge does not say which
    one it came from. Distinct from FileShare / FileShareLink, which model
    sharing rather than content references.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    source = models.ForeignKey(
        File, on_delete=models.CASCADE, related_name="outgoing_links"
    )
    target = models.ForeignKey(
        File, on_delete=models.CASCADE, related_name="incoming_links"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source", "target"], name="unique_file_link"
            ),
        ]

    def __str__(self):
        return f"{self.source_id} -> {self.target_id}"


class ProcessingFailure(models.Model):
    """A file one upload processor keeps failing on.

    A row exists only while the file is failing for that processor: it is
    dropped as soon as the processor succeeds or the file's content is
    replaced, so ``attempts`` counts attempts against the file's current bytes.
    The exception is a run already reading when the content is replaced, which
    records against the old bytes after the row was cleared and costs the new
    content an attempt or two. Parking expires within PARKED_RETRY_AFTER
    regardless, so the row carries no content revision to guard against that.
    """

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    # Must stay non-nullable: parked_file_ids() feeds a NOT IN subquery, where a
    # single NULL makes the predicate UNKNOWN for every row and silently reduces
    # the catch-up to zero files.
    file = models.ForeignKey(
        File,
        on_delete=models.CASCADE,
        related_name="processing_failures",
    )
    # A registered processor name (services/processors.py).
    processor = models.CharField(max_length=32)
    attempts = models.PositiveSmallIntegerField(default=0)
    # Set explicitly by the service: the counter is bumped through a queryset
    # .update() for atomicity, and auto_now only fires inside Model.save().
    last_attempt_at = models.DateTimeField()
    last_error = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["file", "processor"],
                name="files_processingfailure_file_processor",
            )
        ]
        indexes = [
            models.Index(
                fields=["processor", "attempts"], name="files_procfail_proc_attempts"
            )
        ]

    def __str__(self):
        return f"{self.file}: {self.attempts} failed {self.processor} attempt(s)"


class MediaInfo(models.Model):
    """What ffprobe read from an audio or video file: length and codecs.

    Written off-request, once the file's content lands (see
    ``services/media_info.py``), or by the hourly catch-up. A file without a
    row has not been probed yet, or the deployment has no ffprobe.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.OneToOneField(
        File, on_delete=models.CASCADE, related_name="media_info"
    )
    # In seconds. Null when ffprobe could not read the file.
    duration = models.FloatField(null=True, blank=True)
    # ffprobe's codec names ("h264", "hevc", "vp9", "aac", "opus"...). The
    # video codec decides which browsers can play a video.
    video_codec = models.CharField(max_length=32, blank=True, default="")
    audio_codec = models.CharField(max_length=32, blank=True, default="")
    # The file's content_hash when it was probed. A row whose hash no longer
    # matches describes bytes that were replaced, and the catch-up probes the
    # file again.
    content_hash = models.CharField(max_length=64, blank=True, default="")
    probed_at = models.DateTimeField()

    def __str__(self):
        return f"MediaInfo: {self.file_id}"


class DocumentInfo(models.Model):
    """The properties a PDF or an office file declares about itself.

    Written off-request, once the file's content lands (see
    ``services/document_info.py``), or by the hourly catch-up. A file whose
    properties could not be read still has a row, all empty: it has been
    looked at.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.OneToOneField(
        File, on_delete=models.CASCADE, related_name="document_info"
    )
    title = models.CharField(max_length=500, blank=True, default="")
    author = models.CharField(max_length=255, blank=True, default="")
    subject = models.CharField(max_length=500, blank=True, default="")
    keywords = models.CharField(max_length=500, blank=True, default="")
    # Null when the format does not record it (a spreadsheet has no pages).
    page_count = models.PositiveIntegerField(null=True, blank=True)
    # The dates the authoring application wrote, not the file's own
    # created_at / updated_at: an old report uploaded today was written years
    # ago.
    created = models.DateTimeField(null=True, blank=True)
    modified = models.DateTimeField(null=True, blank=True)
    # The file's content_hash when it was read; see MediaInfo.content_hash.
    content_hash = models.CharField(max_length=64, blank=True, default="")
    extracted_at = models.DateTimeField()

    def __str__(self):
        return f"DocumentInfo: {self.file_id}"


class FileLinkState(models.Model):
    """What a note's outgoing links (FileLink rows) were extracted from.

    Written with every reconcile (see ``services/links.py``). A note whose row
    is missing, or whose content or extractor version no longer match it, is
    reconciled again by the hourly catch-up.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.OneToOneField(
        File, on_delete=models.CASCADE, related_name="link_state"
    )
    content_hash = models.CharField(max_length=64, blank=True, default="")
    extractor_version = models.PositiveSmallIntegerField()
    reconciled_at = models.DateTimeField()

    def __str__(self):
        return f"FileLinkState: {self.file_id}"


class SearchIndexState(models.Model):
    """What a file's full-text search document was built from.

    Written with the document itself (see ``services/search_index.py``). A file
    whose row is missing, or whose name, content or extractor version no
    longer match it, is indexed again by the hourly catch-up.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.OneToOneField(
        File, on_delete=models.CASCADE, related_name="search_state"
    )
    name = models.CharField(max_length=255)
    content_hash = models.CharField(max_length=64, blank=True, default="")
    extractor_version = models.PositiveSmallIntegerField()
    indexed_at = models.DateTimeField()

    def __str__(self):
        return f"SearchIndexState: {self.file_id}"


class FileScan(models.Model):
    """The most recent malware-scan verdict for a file.

    One row per scanned file. A file with no row has never been scanned:
    scanning is off, the file predates the feature, or its scan is still
    queued. There is deliberately no "pending" status - writing one would put
    a query on the upload path, and a file whose scan is in flight stays
    readable, so the absence of a row already carries that meaning.

    A content replacement does NOT clear the row; the scan of the new bytes
    overwrites it. That is the conservative direction: an infected file cannot
    be un-quarantined by overwriting it and racing the scan.
    """

    class Status(models.TextChoices):
        CLEAN = "clean", "Clean"
        INFECTED = "infected", "Infected"
        SKIPPED = "skipped", "Skipped"
        ERROR = "error", "Scan failed"

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    # Must stay non-nullable: the blocked-ids subquery feeds a NOT IN, where a
    # single NULL makes the predicate UNKNOWN for every row and would silently
    # empty every search result page.
    file = models.OneToOneField(
        File,
        on_delete=models.CASCADE,
        related_name="scan",
    )
    status = models.CharField(max_length=16, choices=Status.choices, db_index=True)
    signature = models.CharField(max_length=200, blank=True, default="")
    detail = models.CharField(max_length=500, blank=True, default="")
    # The File.content_hash the verdict describes, so a verdict can be told
    # apart from the bytes the file holds now. Not indexed: it is only ever
    # compared against the joined file's own hash, never looked up on its own.
    # Blank for a row written before this field existed, and for a file whose
    # own hash could not be computed - both mean "cannot vouch for these
    # bytes", which is why the backfill treats them as needing a scan.
    content_hash = models.CharField(max_length=64, blank=True, default="")
    # Set explicitly by the task: rows are written through update_or_create and
    # auto_now only fires inside Model.save().
    scanned_at = models.DateTimeField()
    # An administrator's "this detection is wrong". It vouches for the bytes
    # named by content_hash above, not for the row: replacing the content makes
    # the hashes diverge and the file blocks again, before the rescan of the new
    # bytes has even run. Kept beside the verdict rather than replacing it -
    # the signature is what the decision has to be audited against later.
    overridden_at = models.DateTimeField(null=True, blank=True)
    overridden_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    override_reason = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        indexes = [
            models.Index(
                fields=["status", "-scanned_at"], name="file_scan_status_time"
            ),
        ]
        # Its own permission because the built-in three are all disabled on
        # this model, and because reading verdicts and waiving one are not the
        # same trust: the audit surface can be handed out far more widely than
        # the ability to hand a flagged file back to its owner.
        permissions = [("override_filescan", "Can clear a malware quarantine")]

    def __str__(self):
        return f"{self.file}: {self.status}"


class UserStorageQuota(models.Model):
    """Storage limit for one user's personal files.

    No row means the global ``STORAGE_QUOTA_BYTES`` applies; an empty
    ``quota_bytes`` means unlimited. Nothing outside the admin writes here.
    """

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="storage_quota"
    )
    quota_bytes = models.BigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
        help_text="Bytes allowed for personal files. Leave empty for unlimited.",
    )
    note = models.TextField(
        blank=True, help_text="Why this user deviates from the default."
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        limit = "unlimited" if self.quota_bytes is None else f"{self.quota_bytes} bytes"
        return f"{self.user}: {limit}"


class GroupStorageQuota(models.Model):
    """Storage limit for one group's folder.

    No row means unlimited, and so does an empty ``quota_bytes``.
    """

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    group = models.OneToOneField(
        "auth.Group", on_delete=models.CASCADE, related_name="storage_quota"
    )
    quota_bytes = models.BigIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
        help_text="Bytes allowed in this group's folder. Leave empty for unlimited.",
    )
    note = models.TextField(
        blank=True, help_text="Why this group deviates from the default."
    )
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        limit = "unlimited" if self.quota_bytes is None else f"{self.quota_bytes} bytes"
        return f"{self.group}: {limit}"


class StorageUsage(models.Model):
    """Running byte total of one bucket, kept so a quota check reads one row.

    A cache of ``quota.personal_usage`` / ``quota.group_usage``, never the
    source of truth: every write that changes a bucket's total moves it by
    the difference in the same transaction (``services/bucket_usage.py``),
    a missing row is seeded from the aggregate on first read, and a periodic
    task resets any row that drifted from it.

    Exactly one of ``owner`` (the personal bucket) and ``group`` is set.
    """

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    owner = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="storage_usage",
    )
    group = models.OneToOneField(
        "auth.Group",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="storage_usage",
    )
    bytes = models.BigIntegerField(default=0)
    # The highest quota threshold, in percent, the bucket's users were warned
    # of (``services/storage_alerts.py``); 0 for none.
    warned_level = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(owner__isnull=False, group__isnull=True)
                    | Q(owner__isnull=True, group__isnull=False)
                ),
                name="storage_usage_one_bucket",
            ),
        ]

    def __str__(self):
        bucket = f"group {self.group_id}" if self.group_id else f"user {self.owner_id}"
        return f"{bucket}: {self.bytes} bytes"


class UploadSession(models.Model):
    """A file uploaded in chunks, held in a spool file until it is finalized.

    The declared ``size`` counts against the bucket from the moment the
    session opens until it completes or goes away (``quota.reserved_bytes``),
    so sessions that each fit cannot together overflow it. ``received`` is
    the length of the spool that is final: bytes past it are a chunk that
    never finished, and the next append overwrites them.

    A completed session keeps pointing at the file it produced, so a client
    whose finalize answer was lost gets the same answer again rather than a
    404 for an upload that went through.
    """

    class OnConflict(models.TextChoices):
        ERROR = "error", "Error"
        RENAME = "rename", "Rename"
        REPLACE = "replace", "Replace"

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    owner = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="upload_sessions"
    )
    parent = models.ForeignKey(
        File, on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    # The bucket the reservation is charged to, copied from the parent so the
    # quota sum needs no join.
    group = models.ForeignKey(
        "auth.Group", on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    name = models.CharField(max_length=255)
    size = models.BigIntegerField(validators=[MinValueValidator(0)])
    received = models.BigIntegerField(default=0)
    on_conflict = models.CharField(
        max_length=7, choices=OnConflict.choices, default=OnConflict.ERROR
    )
    # The media type the browser declared, which detection cannot always
    # reconstruct (an audio-only MP4 container).
    mime_type = models.CharField(max_length=100, blank=True, default="")
    file = models.ForeignKey(
        File, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    replaced = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Moved by every chunk: what the expiry sweep measures inactivity from.
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.name}: {self.received}/{self.size}"


class FileOperation(models.Model):
    """A batch of file manipulations run off-request, one item at a time.

    The row is both the work order and its report: ``items`` is what was
    asked, ``processed`` how far the runner got, ``counts`` and ``errors``
    what became of each item. An item that cannot go through is recorded and
    the rest carries on, so an operation ends ``completed`` whenever it reached
    the end of its list; ``failed`` means the run itself was lost.

    ``pending`` is waiting in the queue for a worker - before its first slice
    and between two - and ``running`` is in a worker's hands right now.
    """

    class Kind(models.TextChoices):
        MOVE = "move", "Move"
        COPY = "copy", "Copy"
        TRASH = "trash", "Trash"
        RESTORE = "restore", "Restore"
        PURGE = "purge", "Purge"
        EMPTY_TRASH = "empty_trash", "Empty trash"
        EXTRACT = "extract", "Extract"
        OPTIMIZE = "optimize", "Optimize"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    ACTIVE_STATUSES = (Status.PENDING, Status.RUNNING)

    uuid = models.UUIDField(
        primary_key=True, editable=False, unique=True, default=uuid_v7_or_v4
    )
    owner = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="file_operations"
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING
    )
    # Not a foreign key: a folder deleted while the operation waits must read
    # as "gone", and a column emptied by SET_NULL would read as "the root".
    target_uuid = models.UUIDField(null=True, blank=True)
    target_name = models.CharField(max_length=255, blank=True, default="")
    # [{"uuid": ..., "on_conflict": ...}], in the order they are processed.
    items = models.JSONField(default=list)
    total = models.PositiveIntegerField(default=0)
    processed = models.PositiveIntegerField(default=0)
    # Only a copy and an extraction measure bytes, those they read; null until
    # the runner has sized the batch.
    bytes_total = models.BigIntegerField(null=True, blank=True)
    bytes_done = models.BigIntegerField(default=0)
    # {outcome: number of items}, the outcomes being those of
    # ``services.transfers.Outcome`` plus "failed"; and "left_out", a number
    # of files: those in quarantine the folder copies left behind.
    counts = models.JSONField(default=dict)
    # [{"uuid": ..., "name": ..., "reason": ...}], capped by the runner.
    errors = models.JSONField(default=list)
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    # Moved by the runner as it works: what the recovery sweep measures a lost
    # run from.
    heartbeat_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["owner", "-created_at"], name="file_op_owner_created"),
            models.Index(fields=["status", "heartbeat_at"], name="file_op_status_beat"),
        ]

    def __str__(self):
        return f"{self.kind} {self.processed}/{self.total} ({self.status})"

    @property
    def is_active(self):
        return self.status in self.ACTIVE_STATUSES
