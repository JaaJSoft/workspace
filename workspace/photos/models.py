import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import pgettext_lazy

from workspace.common.uuids import uuid_v7_or_v4
from workspace.files.models import File, Tag


class MediaItem(models.Model):
    """What the photo library knows about one photo or video file.

    Written off-request, after the file's content lands (see
    ``services/handlers.py``) or by the hourly catch-up. A file without a row
    has simply not been analyzed yet: there is no pending status, and the
    upload path never writes here.
    """

    class MediaType(models.TextChoices):
        PHOTO = "photo", "Photo"
        VIDEO = "video", "Video"

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.OneToOneField(
        File, on_delete=models.CASCADE, related_name="media_item"
    )
    media_type = models.CharField(
        max_length=8, choices=MediaType.choices, default=MediaType.PHOTO
    )
    # When the picture or the recording was taken: EXIF DateTimeOriginal for a
    # photo, the container's creation date for a video (see services/exif.py
    # and services/video.py for how each is read). Null when the file carries
    # no date: the upload date is a different fact and never stands in. A
    # date written in the file name stands in for missing metadata (see
    # services/filename_dates.py), and follows the name when it is renamed.
    taken_at = models.DateTimeField(null=True, blank=True)
    taken_at_from_name = models.BooleanField(default=False)
    # Set by hand (services/capture_details.py): reading the file again, or
    # renaming it, leaves the date alone.
    taken_at_by_user = models.BooleanField(default=False)
    # As displayed, i.e. with the EXIF orientation or the video rotation
    # applied. Null when the file could not be decoded.
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    camera_make = models.CharField(max_length=128, blank=True, default="")
    camera_model = models.CharField(max_length=128, blank=True, default="")
    # The shooting settings, read from a photo's EXIF (see services/exif.py);
    # a video leaves them null. Null also means "not in the file": no value
    # ever stands in for a missing one.
    lens_make = models.CharField(max_length=128, null=True, blank=True)
    lens_model = models.CharField(max_length=128, null=True, blank=True)
    # Millimetres: the lens's own, and the full-frame equivalent the camera
    # computed for its sensor.
    focal_length = models.FloatField(null=True, blank=True)
    focal_length_35mm = models.PositiveIntegerField(null=True, blank=True)
    f_number = models.FloatField(null=True, blank=True)
    # Seconds.
    exposure_time = models.FloatField(null=True, blank=True)
    iso = models.PositiveIntegerField(null=True, blank=True)
    # EV, signed.
    exposure_bias = models.FloatField(null=True, blank=True)
    flash_fired = models.BooleanField(null=True, blank=True)
    # Signed decimal degrees, where the file says it was taken.
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    # Metres above sea level, negative below it. Only kept with a position.
    altitude = models.FloatField(null=True, blank=True)
    # Set or removed by hand, as taken_at_by_user: all three fields above.
    location_by_user = models.BooleanField(default=False)
    # How sensitive the photo is (files/sensitivity.py), for everyone who can
    # open it: 0 is nothing to hide, and each viewer's blur preference blurs
    # it from its own level on (services/sensitive_photos.py). A choice made
    # by hand (sensitive_by_user, null while nobody made one) wins over the
    # detector's score.
    sensitive_level = models.PositiveSmallIntegerField(default=0)
    sensitive_by_user = models.BooleanField(null=True, blank=True)
    # What the detector made of the bytes: its score, from 0 to 1 (null when
    # the photo could not be decoded), and the detector and content_hash it
    # read. Empty sensitive_model: never checked.
    sensitive_score = models.FloatField(null=True, blank=True)
    sensitive_model = models.CharField(max_length=64, blank=True, default="")
    sensitive_hash = models.CharField(max_length=64, blank=True, default="")
    # The file's content_hash when these values were read. A row whose hash
    # no longer matches the file describes bytes that were replaced, and the
    # catch-up task reads the file again.
    content_hash = models.CharField(max_length=64, blank=True, default="")
    # The version of the reader that wrote the row (ANALYSIS_VERSIONS in
    # services/analysis.py). A row written by an older one is missing fields
    # the current reader fills, and the catch-up task reads the file again.
    # Null for rows written before versions were recorded.
    analysis_version = models.PositiveSmallIntegerField(null=True, blank=True)
    analyzed_at = models.DateTimeField()
    # File.owner and File.group, copied for the two indexes below and kept in
    # step by services/handlers.py. Never read for access. SET_NULL: a row
    # goes with its file, never with an account a late copy still names.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # No index of its own: media_item_group_idx starts with it.
    group = models.ForeignKey(
        "auth.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_index=False,
    )

    class Meta:
        indexes = [
            models.Index(fields=["taken_at"], name="media_item_taken_at_idx"),
            models.Index(
                fields=["latitude", "longitude"], name="media_item_location_idx"
            ),
            # A library in capture order: a timeline page is read from one of
            # these and stops at its last photo, nothing sorted.
            models.Index(
                fields=["owner", "taken_at", "file"],
                condition=models.Q(group__isnull=True),
                name="media_item_personal_idx",
            ),
            models.Index(
                fields=["group", "taken_at", "file"],
                condition=models.Q(group__isnull=False),
                name="media_item_group_idx",
            ),
        ]

    def __str__(self):
        return f"MediaItem: {self.file_id}"

    def save(self, *args, **kwargs):
        # A row written without its tree takes its file's.
        if self._state.adding and self.owner_id is None:
            self.owner_id = self.file.owner_id
            self.group_id = self.file.group_id
        super().save(*args, **kwargs)


class HiddenFile(models.Model):
    """A photo, a video or a folder one user took out of their photo library.

    A folder takes everything under it along, at whatever depth and whatever
    is added to it later. What a user hides is theirs alone: the file stays
    in Files and in the library of everyone else who can open it, and only
    the Hidden view (``?hidden=1``) shows it to them again (see
    ``queries.library_files``).
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "file"], name="photo_hidden_file_unique"
            ),
        ]

    def __str__(self):
        return f"HiddenFile: {self.file_id} for {self.owner_id}"


class Album(models.Model):
    """A titled collection of library photos and videos.

    Items point at ``File`` rows and are never copies: a photo can sit in any
    number of albums without moving in Files, and it stays its owner's. What a
    viewer sees of an album is always narrowed to the files they can open
    (see ``queries.album_files``).

    ``owner`` and ``group`` mirror ``File.owner`` / ``File.group``: a personal
    album has no group, a group album belongs to that group's members and
    ``owner`` records who created it.
    """

    class SortMode(models.TextChoices):
        CAPTURE_DATE = "capture_date", "Capture date"
        MANUAL = "manual", "Manual"

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="photo_albums",
    )
    group = models.ForeignKey(
        "auth.Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="photo_albums",
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    # The file the owner picked. It is only shown while it is an item of the
    # album the viewer can see; otherwise the cover falls back to the most
    # recently added visible item (see ``queries.album_summaries``).
    cover = models.ForeignKey(
        File,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    sort_mode = models.CharField(
        max_length=16, choices=SortMode.choices, default=SortMode.CAPTURE_DATE
    )
    # Whether members with the viewer role may download the originals.
    # Contributors and managers always may.
    allow_download = models.BooleanField(default=True)
    # Additions up to this moment have been announced to the members (see
    # services/album_notifications.py).
    notified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["owner", "group"], name="photo_album_owner_idx"),
            models.Index(fields=["group"], name="photo_album_group_idx"),
        ]

    def __str__(self):
        return f"Album: {self.title}"


class AlbumShareQuerySet(models.QuerySet):
    def reaching(self, user):
        """Shares that let *user* in: addressed to them, to a group they
        belong to or to a project they can open."""
        from workspace.projects.queries import user_project_ids

        return self.filter(
            models.Q(shared_with=user)
            | models.Q(shared_with_group__in=user.groups.all())
            | models.Q(shared_with_project__in=user_project_ids(user))
        )


class AlbumShare(models.Model):
    """A member of an album: a user, an ``auth.Group`` or a project.

    Exactly one target column is set. Group and project shares are resolved
    at read time through the viewer's membership, so joining or leaving
    needs no row change. Someone reached by several shares holds the highest
    of their roles.
    """

    class Role(models.TextChoices):
        VIEWER = "viewer", pgettext_lazy("album role", "Viewer")
        CONTRIBUTOR = "contributor", pgettext_lazy("album role", "Contributor")
        MANAGER = "manager", pgettext_lazy("album role", "Manager")

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name="shares")
    shared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    shared_with = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="album_shares",
    )
    shared_with_group = models.ForeignKey(
        "auth.Group",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="album_shares",
    )
    shared_with_project = models.ForeignKey(
        "projects.Project",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="album_shares",
    )
    role = models.CharField(max_length=12, choices=Role.choices, default=Role.VIEWER)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = AlbumShareQuerySet.as_manager()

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
                name="photo_album_share_one_target",
            ),
            models.UniqueConstraint(
                fields=["album", "shared_with"],
                condition=models.Q(shared_with__isnull=False),
                name="photo_album_share_unique_user",
            ),
            models.UniqueConstraint(
                fields=["album", "shared_with_group"],
                condition=models.Q(shared_with_group__isnull=False),
                name="photo_album_share_unique_group",
            ),
            models.UniqueConstraint(
                fields=["album", "shared_with_project"],
                condition=models.Q(shared_with_project__isnull=False),
                name="photo_album_share_unique_project",
            ),
        ]
        indexes = [
            models.Index(fields=["shared_with"], name="photo_album_share_user_idx"),
            models.Index(
                fields=["shared_with_group"], name="photo_album_share_group_idx"
            ),
            models.Index(
                fields=["shared_with_project"], name="photo_album_share_proj_idx"
            ),
        ]

    def __str__(self):
        return f"AlbumShare: {self.album_id} -> {self.target}"

    @property
    def target(self):
        """The user, group or project this share is addressed to."""
        return self.shared_with or self.shared_with_group or self.shared_with_project


def _album_link_token():
    return secrets.token_urlsafe(24)


class AlbumLink(models.Model):
    """A public link to an album: a grid and a viewer, without an account.

    The token is the only credential. It reaches the album's items alone,
    and only those its contributors vouch for (see ``queries.link_files``).
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name="links")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    token = models.CharField(max_length=44, unique=True, default=_album_link_token)
    # A password hash (make_password), empty for none.
    password = models.CharField(max_length=128, blank=True, default="")
    expires_at = models.DateTimeField(null=True, blank=True)
    # Off by default: the originals carry their EXIF, the place included.
    allow_download = models.BooleanField(default=False)
    view_count = models.PositiveIntegerField(default=0)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["album", "created_at"], name="photo_album_link_idx"),
        ]

    def __str__(self):
        return f"AlbumLink: {self.album_id}"

    @property
    def is_expired(self):
        return self.expires_at is not None and self.expires_at <= timezone.now()

    @property
    def has_password(self):
        return bool(self.password)


class AlbumItem(models.Model):
    """One file in one album.

    ``position`` is sparse (see ``services.albums.POSITION_GAP``): adding an
    item or moving a few writes those rows alone, so several people adding
    at once never rewrite each other's order. Two rows may share a position
    after a race; the order breaks the tie on the file's uuid.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name="items")
    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="album_items")
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    added_at = models.DateTimeField(default=timezone.now)
    position = models.BigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["album", "file"], name="photo_album_item_unique_file"
            ),
        ]
        indexes = [
            models.Index(fields=["album", "position"], name="photo_album_item_pos_idx"),
        ]

    def __str__(self):
        return f"AlbumItem: {self.file_id} in {self.album_id}"


class FaceAnalysis(models.Model):
    """That a photo or a video was read for faces: which bytes, by which
    backend, for whom.

    A file with no face gets a row too, so the catch-up does not read it
    again every hour. Any mismatch with the file (new bytes, another backend,
    another owner, an older pipeline) makes it pending again.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.OneToOneField(
        File, on_delete=models.CASCADE, related_name="face_analysis"
    )
    # Whose library the faces went to: the file's owner when it was read.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    content_hash = models.CharField(max_length=64, blank=True, default="")
    backend = models.CharField(max_length=32)
    version = models.PositiveSmallIntegerField()
    face_count = models.PositiveSmallIntegerField(default=0)
    analyzed_at = models.DateTimeField()

    def __str__(self):
        return f"FaceAnalysis: {self.file_id}"


class FaceCluster(models.Model):
    """Faces the grouping believes are one person, in one user's library.

    Deliberately not called a person: a cluster may still be two look-alikes,
    and one person often spans several clusters (a child growing up, a beard,
    glasses), each kept compact so its centroid stays useful. Naming links a
    cluster to a ``people.Person``; several clusters may link to the same one.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="face_clusters",
    )
    # The face shown for the cluster. Picked as the best one when the cluster
    # is created, or by the user; re-picked when it leaves the cluster.
    cover = models.ForeignKey(
        "Face", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # When the user picked the cover; null while it is the automatic one. A
    # person of several clusters shows the most recently picked cover.
    cover_chosen_at = models.DateTimeField(null=True, blank=True)
    # Who the faces are. Two clusters of one person are one person for the
    # one-face-per-photo rule too, which the services enforce: the database
    # constraint on Face only spans one cluster.
    person = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    hidden = models.BooleanField(default=False)
    # Quality-weighted mean of the members' embeddings, unit length, float32.
    centroid = models.BinaryField(null=True, blank=True)
    face_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["owner", "hidden", "-face_count"],
                name="face_cluster_listing_idx",
            ),
        ]

    def __str__(self):
        return f"FaceCluster: {self.uuid}"


class Face(models.Model):
    """One face found in one photo of its owner's library, or one person
    seen in one of its videos."""

    class Assignment(models.TextChoices):
        # The grouping's call: it may move the face.
        AUTO = "auto", "Automatic"
        # The user put the face in its cluster: never moved automatically.
        CONFIRMED = "confirmed", "Confirmed"
        # The user took the face out of automatic grouping: it stays out
        # until they place it themselves.
        REJECTED = "rejected", "Rejected"
        # Nobody the user cares about (a stranger, a poster): out of grouping
        # and out of the faces waiting for a person, until unhidden.
        HIDDEN = "hidden", "Hidden"
        # Someone already named in the same photo or video (a collage, a
        # person the tracking split in two): that other face stands for them.
        # Out of grouping and out of the faces waiting for a person, until the
        # user places it.
        DUPLICATE = "duplicate", "Duplicate"

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="faces")
    # The vector index partition: grouping never looks past one user's faces.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    # The box, as fractions of the photo as displayed (EXIF orientation
    # applied), so it holds at any rendering size.
    box_x = models.FloatField()
    box_y = models.FloatField()
    box_width = models.FloatField()
    box_height = models.FloatField()
    # Eyes, nose tip, mouth corners: [[x, y], ...] as fractions, like the box.
    landmarks = models.JSONField(default=list)
    detector_score = models.FloatField()
    # 0 to 1: how recognizable the face is (FaceBackend.quality).
    # A low-quality face never seeds a cluster and weighs less in a centroid.
    quality = models.FloatField()
    # The source of the photos.indexes.FACE_EMBEDDINGS vector index.
    embedding = models.BinaryField(null=True, blank=True)
    cluster = models.ForeignKey(
        FaceCluster,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="faces",
    )
    assignment = models.CharField(
        max_length=10, choices=Assignment.choices, default=Assignment.AUTO
    )
    # The cluster the user said this face is not: never proposed again.
    rejected_cluster = models.ForeignKey(
        FaceCluster,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # Storage path of the square WebP crop shown for the face.
    crop = models.CharField(max_length=255, blank=True, default="")
    # Seconds into a video, as a player counts them, of the frame the box,
    # the landmarks and the crop come from. Null for a photo, and only for a
    # photo: it is what tells a video's faces apart.
    timestamp = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Two faces of one photo are two people, whatever the embeddings
            # say. NULLs are distinct, so any number of faces may be ungrouped.
            models.UniqueConstraint(
                fields=["file", "cluster"], name="face_one_per_photo_per_cluster"
            ),
        ]
        indexes = [
            models.Index(fields=["owner", "cluster"], name="face_owner_cluster_idx"),
        ]

    def __str__(self):
        return f"Face: {self.uuid}"


class PhotoEmbedding(models.Model):
    """One photo's place in the image embedding space, or one key frame of a
    video's: what it shows, as a vector that a similar photo, or a sentence
    describing it, lands near.

    Written off-request (services/photo_embeddings.py), every row of a file
    at once. A photo has one row, a video one per key frame. A file that could
    not be read gets a single row with no vector, so the catch-up does not
    read it again every hour. Any mismatch with the file (new bytes, another
    owner, another model) makes it pending again. Never a way to tell people
    apart: identity is the face pipeline's.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.ForeignKey(
        File, on_delete=models.CASCADE, related_name="photo_embeddings"
    )
    # The vector index partition: the file's owner when it was read.
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    content_hash = models.CharField(max_length=64, blank=True, default="")
    # The backend's model key (EmbeddingBackend.model_key): vectors of two
    # models are of two spaces, never compared.
    model = models.CharField(max_length=128)
    # The source of the photos.indexes.PHOTO_EMBEDDINGS vector index.
    embedding = models.BinaryField(null=True, blank=True)
    # Seconds into a video, as a player counts them, of the key frame the
    # vector comes from. Null for a photo, and for a video that has no vector.
    timestamp = models.FloatField(null=True, blank=True)
    # Storage path of the key frame as a WebP: what a ranking shows of the
    # moment that matched. Empty for a photo.
    frame = models.CharField(max_length=255, blank=True, default="")
    analyzed_at = models.DateTimeField()
    # When the file was given its automatic tags (services/auto_tags.py), on
    # every row of the file, reset with every new vector or a new owner.
    auto_tagged_at = models.DateTimeField(null=True, blank=True)
    # Labels of the classic tags the file was judged for, each judged once.
    auto_tags_judged = models.JSONField(default=list, blank=True)
    # auto_tags.table_digest of the table last judged under; another means pending.
    auto_tag_table = models.CharField(max_length=16, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["file"],
                condition=models.Q(timestamp__isnull=True),
                name="photo_embedding_one_untimed_per_file",
            ),
        ]

    def __str__(self):
        return f"PhotoEmbedding: {self.file_id}"


class ClassicTagMapping(models.Model):
    """The tag of an owner that automatic tagging places for one classic tag
    (services/tag_vocabulary.py), whatever it is called now: created in the
    owner's language, it stays the one tag of that classic tag through a
    rename or a language change. Deleting the tag drops the mapping, and the
    next photo showing it creates a new one."""

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    # ClassicTag.label: the Open Images label, never translated.
    label = models.CharField(max_length=100)
    # Not unique: an owner may rename two classic tags' tags to one name.
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "label"], name="classic_tag_mapping_per_owner"
            ),
        ]

    def __str__(self):
        return f"ClassicTagMapping: {self.label}"


class AppearanceAnalysis(models.Model):
    """That a photo was read for the people in it: which bytes, by which
    embedding model, for whom.

    A photo with nobody in it gets a row too, so the catch-up does not read
    it again every hour. Any mismatch with the file (new bytes, another owner,
    another model, an older pipeline) makes it pending again.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.OneToOneField(
        File, on_delete=models.CASCADE, related_name="appearance_analysis"
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    content_hash = models.CharField(max_length=64, blank=True, default="")
    # The embedding backend's model key: vectors of two models are of two
    # spaces, never compared.
    model = models.CharField(max_length=128)
    version = models.PositiveSmallIntegerField()
    analyzed_at = models.DateTimeField()

    def __str__(self):
        return f"AppearanceAnalysis: {self.file_id}"


class Appearance(models.Model):
    """One person found in one photo of its owner's library by their body,
    face or no face: what they wear names them within a few hours of a photo
    where their face did (services/appearance_suggestions.py).

    Part of face grouping: the same opt-in, the same purge.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    file = models.ForeignKey(File, on_delete=models.CASCADE, related_name="appearances")
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    # The person's box, as fractions of the photo as displayed, like a face's.
    box_x = models.FloatField()
    box_y = models.FloatField()
    box_width = models.FloatField()
    box_height = models.FloatField()
    detector_score = models.FloatField()
    # The torso under the head, in the space of the model its analysis
    # records: unit length, float32.
    embedding = models.BinaryField(null=True, blank=True)
    # Storage path of the WebP of the torso, shown in the review.
    crop = models.CharField(max_length=255, blank=True, default="")
    # Who the user said it is: the photo is theirs from then on.
    person = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # Who the same clothes nearby say it is, until the user answers.
    suggested_person = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    suggestion_distance = models.FloatField(null=True, blank=True)
    # Who the user said it is not: never suggested again.
    rejected_person = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # Nobody the user cares about: never suggested again.
    hidden = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["owner", "person"], name="appearance_owner_person_idx"
            ),
            models.Index(
                fields=["owner", "suggested_person"],
                name="appearance_suggestion_idx",
            ),
        ]

    def __str__(self):
        return f"Appearance: {self.uuid}"
