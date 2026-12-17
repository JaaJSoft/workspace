from datetime import timedelta
from functools import cached_property

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from workspace.common.datetimes import localdate_or_utc
from workspace.common.serializers import (
    ApiModelSerializer,
    InstantField,
    SummaryField,
    UuidListSerializer,
)
from workspace.files.models import File
from workspace.files.sensitivity import blur_preference, is_blurred
from workspace.files.serializers import FolderSummarySerializer
from workspace.files.services.thumbnails.versions import versioned_thumbnail_url
from workspace.people.models import Person
from workspace.people.queries import user_persons
from workspace.people.services.ages import age_in_months
from workspace.projects.models import Project
from workspace.projects.queries import user_project_ids
from workspace.projects.serializers import ProjectSummarySerializer
from workspace.users.queries import nameable_groups
from workspace.users.serializers import GroupSummarySerializer, UserSummarySerializer
from workspace.users.services.settings import get_user_timezone

from .models import (
    Album,
    AlbumLink,
    AlbumShare,
    Appearance,
    Face,
    FaceCluster,
    HiddenFile,
    MediaItem,
)
from .queries import album_files, user_face_clusters, user_faces
from .services import capture_details
from .services.album_cards import album_cards

User = get_user_model()

_MAX_SHIFT_MINUTES = int(capture_details.MAX_SHIFT / timedelta(minutes=1))
# DRF's own message, so the answer reads like any other missing field.
_REQUIRED = serializers.Field.default_error_messages["required"]


def _user(serializer):
    return serializer.context["request"].user


def _per_root(serializer, name, build):
    """What *build* answers for every row the root serializer was handed,
    computed once: a list pays for it as a single row does."""
    root = serializer.root
    if not hasattr(root, name):
        rows = root.instance
        if not isinstance(root, serializers.ListSerializer):
            rows = [] if rows is None else [rows]
        setattr(root, name, build(list(rows)))
    return getattr(root, name)


# --- small objects ---------------------------------------------------------------


class UuidSummarySerializer(serializers.Serializer):
    """A row named by its identifier alone: what addresses it is enough."""

    uuid = serializers.UUIDField(source="pk")


class PersonSummarySerializer(serializers.Serializer):
    """A contact of People, as a face or a cluster names one."""

    uuid = serializers.UUIDField(source="pk")
    name = serializers.CharField(source="display_name")


class TagSummarySerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    name = serializers.CharField()
    color = serializers.CharField()
    icon = serializers.CharField()


# --- media -------------------------------------------------------------------------


def _file_url(file_obj, name):
    return reverse(name, kwargs={"uuid": file_obj.pk})


class MediaSerializer(ApiModelSerializer):
    """A photo or a video of the library: a file, read with what the library
    knows of it. Its uuid is the file's."""

    type = serializers.ChoiceField(
        source="media_item.media_type",
        choices=MediaItem.MediaType.choices,
        read_only=True,
    )
    taken_at = InstantField(
        source="media_item.taken_at",
        allow_null=True,
        required=False,
        help_text=(
            "When it was taken. Writing an instant corrects it for everyone "
            "who can open the file; null hands the date back to the file."
        ),
    )
    width = serializers.IntegerField(source="media_item.width", read_only=True)
    height = serializers.IntegerField(source="media_item.height", read_only=True)
    duration = serializers.SerializerMethodField(
        help_text="Seconds of a video; null for a photo."
    )
    latitude = serializers.FloatField(
        source="media_item.latitude",
        allow_null=True,
        required=False,
        min_value=-90,
        max_value=90,
    )
    longitude = serializers.FloatField(
        source="media_item.longitude",
        allow_null=True,
        required=False,
        min_value=-180,
        max_value=180,
    )
    camera_make = serializers.CharField(source="media_item.camera_make", read_only=True)
    camera_model = serializers.CharField(
        source="media_item.camera_model", read_only=True
    )
    sensitive_level = serializers.IntegerField(
        source="media_item.sensitive_level",
        read_only=True,
        help_text="From 0 (nothing to hide) to 4.",
    )
    is_blurred = serializers.SerializerMethodField(
        help_text=(
            "Blurred under the caller's blur preference, the level of the "
            "`core` `sensitive_blur` setting: what the `blurred` filter reads."
        )
    )
    is_favorite = serializers.BooleanField(read_only=True)
    is_hidden = serializers.BooleanField(
        read_only=True,
        help_text=(
            "Hidden from the caller's library, on its own or through a folder "
            "they hid around it."
        ),
    )
    owner = UserSummarySerializer(read_only=True)
    group = GroupSummarySerializer(read_only=True, allow_null=True)
    tags = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()
    content_url = serializers.SerializerMethodField()
    download_url = serializers.SerializerMethodField()
    url = serializers.SerializerMethodField()

    class Meta:
        model = File
        fields = [
            "uuid",
            "name",
            "type",
            "mime_type",
            "size",
            "taken_at",
            "width",
            "height",
            "duration",
            "latitude",
            "longitude",
            "camera_make",
            "camera_model",
            "sensitive_level",
            "is_blurred",
            "is_favorite",
            "is_hidden",
            "owner",
            "group",
            "tags",
            "thumbnail_url",
            "content_url",
            "download_url",
            "url",
            "created_at",
        ]
        read_only_fields = ["uuid", "name", "mime_type", "size", "created_at"]

    def get_is_blurred(self, file_obj) -> bool:
        preference = _per_root(
            self, "_blur_preference", lambda rows: blur_preference(_user(self))
        )
        return is_blurred(file_obj.media_item.sensitive_level, preference)

    def get_duration(self, file_obj) -> float | None:
        info = getattr(file_obj, "media_info", None)
        return info.duration if info is not None else None

    @extend_schema_field(TagSummarySerializer(many=True))
    def get_tags(self, file_obj):
        # The view prefetches the caller's own tags: a tag is private.
        tags = [link.tag for link in file_obj.file_tags.all()]
        return TagSummarySerializer(tags, many=True).data

    def get_thumbnail_url(self, file_obj) -> str | None:
        if not file_obj.has_thumbnail:
            return None
        return versioned_thumbnail_url(_file_url(file_obj, "file-thumbnail"), file_obj)

    def get_content_url(self, file_obj) -> str:
        return _file_url(file_obj, "file-content")

    def get_download_url(self, file_obj) -> str:
        return _file_url(file_obj, "file-download")

    def get_url(self, file_obj) -> str:
        return f"{reverse('photos_ui:index')}?scope=all&open={file_obj.pk}"

    def validate(self, attrs):
        place = attrs.get("media_item", {})
        if ("latitude" in place) != ("longitude" in place):
            missing = "longitude" if "latitude" in place else "latitude"
            raise serializers.ValidationError({missing: [_REQUIRED]})
        if "latitude" in place and (place["latitude"] is None) != (
            place["longitude"] is None
        ):
            raise serializers.ValidationError(
                {"longitude": [_("Give both coordinates, or null for both.")]}
            )
        return attrs


class RankedMediaSerializer(MediaSerializer):
    """A photo or a video of a ranking, with what the ranking knows of it.

    Read from ``match``, the ``similarity.Match`` the view sets on the row.
    """

    distance = serializers.FloatField(
        source="match.distance",
        read_only=True,
        help_text="How far it is from what was asked: the smaller, the closer.",
    )
    is_near_duplicate = serializers.BooleanField(
        source="match.near_duplicate",
        read_only=True,
        help_text=(
            "Almost the same shot as the photo compared with; always false "
            "in a search by description."
        ),
    )
    match_offset = serializers.FloatField(
        source="match.timestamp",
        read_only=True,
        allow_null=True,
        help_text=(
            "Seconds into a video of the moment that matched; null for a photo."
        ),
    )
    match_frame_url = serializers.SerializerMethodField(
        help_text="The picture of that moment; null for a photo."
    )

    class Meta(MediaSerializer.Meta):
        fields = [
            *MediaSerializer.Meta.fields,
            "distance",
            "is_near_duplicate",
            "match_offset",
            "match_frame_url",
        ]

    def get_match_frame_url(self, file_obj) -> str | None:
        frame = file_obj.match.frame_id
        if frame is None:
            return None
        return reverse("photos-video-frame", kwargs={"uuid": frame})


class CaptureEditSerializer(serializers.Serializer):
    """The correction a batch applies to the date and the place of a selection."""

    date_mode = serializers.ChoiceField(
        choices=["shift", "set", "restore"],
        required=False,
        allow_null=True,
        help_text=(
            "`shift` moves each date by `shift_minutes` (undated ones are "
            "skipped), `set` dates them on `date` at `time` in the caller's "
            "timezone (without a time each keeps its own, undated ones land at "
            "noon), `restore` hands the date back to the file."
        ),
    )
    shift_minutes = serializers.IntegerField(
        required=False, min_value=-_MAX_SHIFT_MINUTES, max_value=_MAX_SHIFT_MINUTES
    )
    date = serializers.DateField(required=False)
    time = serializers.TimeField(required=False, allow_null=True)
    location_mode = serializers.ChoiceField(
        choices=["set", "clear", "restore"],
        required=False,
        allow_null=True,
        help_text=(
            "`set` places them at `latitude`, `longitude`, `clear` removes "
            "the place, `restore` hands it back to the file."
        ),
    )
    latitude = serializers.FloatField(required=False, min_value=-90, max_value=90)
    longitude = serializers.FloatField(required=False, min_value=-180, max_value=180)

    def validate(self, attrs):
        date_mode = attrs.get("date_mode")
        location_mode = attrs.get("location_mode")
        if not date_mode and not location_mode:
            raise serializers.ValidationError(_("Nothing to change."))
        if date_mode == "shift" and not attrs.get("shift_minutes"):
            raise serializers.ValidationError(
                {"shift_minutes": _("A shift needs a number of minutes other than 0.")}
            )
        if date_mode == "set" and "date" not in attrs:
            raise serializers.ValidationError({"date": _REQUIRED})
        if location_mode == "set":
            for field in ("latitude", "longitude"):
                if field not in attrs:
                    raise serializers.ValidationError({field: _REQUIRED})
        return attrs


MAP_COLUMNS = [
    "uuid",
    "latitude",
    "longitude",
    "month",
    "is_video",
    "sensitive_level",
    "thumbnail_version",
]


class MediaMapSerializer(serializers.Serializer):
    columns = serializers.ListField(
        child=serializers.CharField(),
        help_text="What each position of a point holds.",
    )
    points = serializers.ListField(
        child=serializers.ListField(),
        help_text=(
            "One list per located photo or video, newest first, undated last: "
            "its uuid, its latitude, its longitude, its month (year * 12 + "
            "month - 1 in the caller's timezone, null when undated), 1 for a "
            "video, its sensitivity level, and the version its thumbnail's URL "
            "carries (null without a thumbnail, empty for one never drawn again)."
        ),
    )


# --- albums ------------------------------------------------------------------------


@extend_schema_field({"type": "string", "format": "uuid", "nullable": True})
class _CoverField(serializers.UUIDField):
    """The uuid of one of the album's photos on the way in; the photo shown
    for the album on the way out."""

    def get_attribute(self, album):
        return album

    def to_representation(self, album):
        cover = self.parent.card(album).cover
        return {"uuid": str(cover.pk)} if cover is not None else None


class AlbumSerializer(ApiModelSerializer):
    title = serializers.CharField(max_length=255, trim_whitespace=True)
    description = serializers.CharField(
        required=False, allow_blank=True, max_length=2000, trim_whitespace=True
    )
    owner = UserSummarySerializer(read_only=True)
    group = GroupSummarySerializer(
        read_only=True, allow_null=True, help_text="The group of a group album."
    )
    role = serializers.SerializerMethodField(
        help_text="The caller's role: owner, manager, contributor or viewer."
    )
    item_count = serializers.SerializerMethodField(
        help_text="The photos and videos the caller sees in it."
    )
    cover = _CoverField(
        required=False,
        allow_null=True,
        help_text=(
            "The photo shown for the album: the one chosen, or the most "
            "recently added while none is. Write the uuid of one of its "
            "photos, or null to go back to the most recent."
        ),
    )
    cover_url = serializers.SerializerMethodField()
    cover_sensitive_level = serializers.SerializerMethodField(
        help_text="The cover's sensitivity level, from 0 (nothing to hide) to 4."
    )
    url = serializers.SerializerMethodField()

    class Meta:
        model = Album
        fields = [
            "uuid",
            "title",
            "description",
            "sort_mode",
            "owner",
            "group",
            "role",
            "allow_download",
            "item_count",
            "cover",
            "cover_url",
            "cover_sensitive_level",
            "url",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["uuid", "created_at", "updated_at"]

    def card(self, album):
        cards = _per_root(
            self,
            "_album_cards",
            lambda albums: {
                card.album.pk: card for card in album_cards(_user(self), albums)
            },
        )
        return cards[album.pk]

    def get_role(self, album) -> str | None:
        return self.card(album).role

    def get_item_count(self, album) -> int:
        return self.card(album).count

    def get_cover_url(self, album) -> str | None:
        return self.card(album).cover_url or None

    def get_cover_sensitive_level(self, album) -> int:
        return self.card(album).cover_sensitive_level

    def get_url(self, album) -> str:
        return reverse("photos_ui:album", args=[album.pk])

    def validate_cover(self, value):
        if value is None:
            return None
        cover = None
        if self.instance is not None:
            cover = album_files(_user(self), self.instance).filter(pk=value).first()
        if cover is None:
            raise serializers.ValidationError(
                _("The cover must be a photo of the album.")
            )
        return cover


class AlbumItemSerializer(serializers.Serializer):
    """A photo or a video of an album, served through the album: a member
    sees it whether or not they can open the file in Files."""

    uuid = serializers.UUIDField(source="file.pk")
    name = serializers.CharField(source="file.name")
    type = serializers.ChoiceField(
        source="file.media_item.media_type", choices=MediaItem.MediaType.choices
    )
    taken_at = InstantField(source="file.media_item.taken_at", allow_null=True)
    width = serializers.IntegerField(source="file.media_item.width", allow_null=True)
    height = serializers.IntegerField(source="file.media_item.height", allow_null=True)
    sensitive_level = serializers.IntegerField(source="file.media_item.sensitive_level")
    added_by = UserSummarySerializer(allow_null=True)
    added_at = InstantField()
    thumbnail_url = serializers.SerializerMethodField()
    content_url = serializers.SerializerMethodField()
    download_url = serializers.SerializerMethodField()

    def _url(self, item, name):
        return reverse(name, args=[item.album_id, item.file_id])

    def get_thumbnail_url(self, item) -> str | None:
        if not item.file.has_thumbnail:
            return None
        return versioned_thumbnail_url(
            self._url(item, "photo-album-item-thumbnail"), item.file
        )

    def get_content_url(self, item) -> str:
        return self._url(item, "photo-album-item-content")

    def get_download_url(self, item) -> str:
        return self._url(item, "photo-album-item-download")


class AlbumItemMoveSerializer(UuidListSerializer):
    before = serializers.UUIDField(
        required=False, help_text="The photo of the album to land right before."
    )
    after = serializers.UUIDField(
        required=False, help_text="The photo of the album to land right after."
    )

    def validate(self, attrs):
        if "before" in attrs and "after" in attrs:
            raise serializers.ValidationError(
                {"after": [_("Give either before or after, not both.")]}
            )
        return attrs


class AlbumLeaveSerializer(serializers.Serializer):
    remove_items = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Take the photos the caller added out of the album with them.",
    )


# --- sharing -----------------------------------------------------------------------


def _active_users(queryset, context):
    return queryset.filter(is_active=True)


def _nameable_groups(queryset, context):
    return queryset.filter(pk__in=nameable_groups(context["request"].user))


def _own_projects(queryset, context):
    return queryset.filter(pk__in=user_project_ids(context["request"].user))


class AlbumShareSerializer(ApiModelSerializer):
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
        model = AlbumShare
        fields = ["uuid", "role", "user", "group", "project", "created_at"]
        read_only_fields = ["uuid", "created_at"]
        extra_kwargs = {"role": {"required": True}}
        # The model's own checks would name the columns, not the fields.
        validators = []

    def validate(self, attrs):
        targets = {
            name: attrs[column]
            for name, column in (
                ("user", "shared_with"),
                ("group", "shared_with_group"),
                ("project", "shared_with_project"),
            )
            if attrs.get(column) is not None
        }
        if self.instance is not None:
            if targets:
                name = next(iter(targets))
                raise serializers.ValidationError(
                    {name: [_("This cannot be changed once set.")]}
                )
            return attrs
        if len(targets) != 1:
            raise serializers.ValidationError(
                _("Give exactly one of user, group and project.")
            )
        album = self.context["album"]
        (name, target), *_rest = targets.items()
        if name == "user":
            if target.pk == _user(self).pk:
                raise serializers.ValidationError(
                    {"user": [_("Cannot share with yourself.")]}
                )
            if album.group_id is None and target.pk == album.owner_id:
                raise serializers.ValidationError(
                    {"user": [_("The owner already holds the album.")]}
                )
        column = {
            "user": "shared_with",
            "group": "shared_with_group",
            "project": "shared_with_project",
        }[name]
        if AlbumShare.objects.filter(album=album, **{column: target}).exists():
            raise serializers.ValidationError(
                {name: [_("The album is already shared with them.")]}
            )
        return attrs


class AlbumLinkSerializer(ApiModelSerializer):
    password = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        max_length=128,
        trim_whitespace=False,
    )
    has_password = serializers.BooleanField(read_only=True)
    allow_download = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Lets visitors download the originals, EXIF included.",
    )
    url = serializers.SerializerMethodField(
        help_text="The page anyone holding the link opens, without an account."
    )

    class Meta:
        model = AlbumLink
        fields = [
            "uuid",
            "url",
            "password",
            "has_password",
            "expires_at",
            "allow_download",
            "view_count",
            "last_accessed_at",
            "created_at",
        ]
        read_only_fields = ["uuid", "view_count", "last_accessed_at", "created_at"]

    def get_url(self, link) -> str:
        return reverse("photos_ui:shared_album", args=[link.token])

    def validate_expires_at(self, value):
        if value is not None and value <= timezone.now():
            raise serializers.ValidationError(_("The expiry must be in the future."))
        return value


class AlbumLinkVerifySerializer(serializers.Serializer):
    password = serializers.CharField(trim_whitespace=False, max_length=128)


# --- hidden ------------------------------------------------------------------------


class HiddenSerializer(ApiModelSerializer):
    """A photo, a video or a folder the caller hid from their library. Its
    uuid is the file's or the folder's."""

    uuid = serializers.UUIDField(source="file.pk")
    type = serializers.SerializerMethodField()
    name = serializers.CharField(source="file.name")
    path = serializers.SerializerMethodField()
    group = GroupSummarySerializer(source="file.group", allow_null=True)
    hidden_at = InstantField(source="created_at")

    class Meta:
        model = HiddenFile
        fields = ["uuid", "type", "name", "path", "group", "hidden_at"]

    @extend_schema_field({"type": "string", "enum": ["folder", "media"]})
    def get_type(self, hidden) -> str:
        return "folder" if hidden.file.node_type == File.NodeType.FOLDER else "media"

    def get_path(self, hidden) -> str:
        node = hidden.file
        return node.path or node.name


# --- import folder -----------------------------------------------------------------


class ImportFolderSerializer(serializers.Serializer):
    folder = FolderSummarySerializer(
        allow_null=True,
        help_text="Null while the default folder has not been created yet.",
    )
    name = serializers.CharField()
    path = serializers.CharField()
    group = GroupSummarySerializer(allow_null=True)
    dav_path = serializers.CharField(
        allow_null=True,
        help_text=(
            "Where a phone backup app writes into it, under the WebDAV mount: "
            "offered for a personal folder only."
        ),
    )


class ImportFolderChoiceSerializer(serializers.Serializer):
    folder = serializers.UUIDField(help_text="A folder the caller can add files to.")


# --- faces -------------------------------------------------------------------------


def _own_clusters(queryset, context):
    return queryset.filter(pk__in=user_face_clusters(context["request"].user))


def _own_faces(queryset, context):
    return queryset.filter(pk__in=user_faces(context["request"].user))


def _reachable_persons(queryset, context):
    return queryset.filter(pk__in=user_persons(context["request"].user))


def _crop_url(face_id):
    return reverse("photos-face-crop", kwargs={"uuid": face_id}) if face_id else None


class FaceClusterSerializer(ApiModelSerializer):
    person = SummaryField(
        PersonSummarySerializer,
        queryset=Person.objects.all(),
        narrow=_reachable_persons,
        required=False,
        allow_null=True,
        help_text=(
            "The contact (People) this cluster is; write one to name the "
            "cluster, null to clear its name."
        ),
    )
    is_hidden = serializers.BooleanField(source="hidden", required=False)
    photo_count = serializers.IntegerField(
        read_only=True, help_text="Photos in the library showing this person."
    )
    cover = SummaryField(
        UuidSummarySerializer,
        queryset=Face.objects.all(),
        narrow=_own_faces,
        required=False,
        help_text="The face shown for the cluster: one of its own.",
    )
    cover_url = serializers.SerializerMethodField()

    class Meta:
        model = FaceCluster
        fields = [
            "uuid",
            "person",
            "is_hidden",
            "photo_count",
            "face_count",
            "cover",
            "cover_url",
            "created_at",
        ]
        read_only_fields = ["uuid", "face_count", "created_at"]

    def get_cover_url(self, cluster) -> str | None:
        return _crop_url(cluster.cover_id)

    def to_representation(self, cluster):
        data = super().to_representation(cluster)
        if not getattr(cluster, "person_visible", False):
            data["person"] = None
        return data


class FaceClusterCreateSerializer(serializers.Serializer):
    face = serializers.UUIDField(
        help_text="The face the new cluster starts from; it leaves its current one."
    )


class FaceClusterMergeSerializer(serializers.Serializer):
    clusters = serializers.ListField(
        child=serializers.UUIDField(),
        allow_empty=False,
        max_length=100,
        help_text="The clusters to fold into this one; they are deleted.",
    )
    person = serializers.UUIDField(
        required=False,
        help_text=(
            "The contact the merged cluster is named after, when the clusters "
            "are named after different people: one of theirs."
        ),
    )


class FaceClusterReviewSerializer(serializers.Serializer):
    confirmed = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        max_length=500,
        help_text="Faces of the cluster that are this person.",
    )
    rejected = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
        max_length=500,
        help_text="Faces of the cluster that are not this person.",
    )

    def validate(self, data):
        if set(data["confirmed"]) & set(data["rejected"]):
            raise serializers.ValidationError(
                _("A face cannot be both confirmed and rejected.")
            )
        return data


class FaceBoxSerializer(serializers.Serializer):
    x = serializers.FloatField(source="box_x")
    y = serializers.FloatField(source="box_y")
    width = serializers.FloatField(source="box_width")
    height = serializers.FloatField(source="box_height")


class FaceSerializer(ApiModelSerializer):
    media = UuidSummarySerializer(source="file", read_only=True)
    box = FaceBoxSerializer(
        source="*",
        read_only=True,
        help_text="As fractions of the displayed photo.",
    )
    cluster = SummaryField(
        UuidSummarySerializer,
        queryset=FaceCluster.objects.all(),
        narrow=_own_clusters,
        required=False,
        allow_null=True,
        help_text="Write a cluster to say this face is that person.",
    )
    person = SummaryField(
        PersonSummarySerializer,
        queryset=Person.objects.all(),
        narrow=_reachable_persons,
        required=False,
        allow_null=True,
        help_text=(
            "The contact its cluster is named after. Write one to say this "
            "face is that contact: it joins the contact's closest cluster, or "
            "a new one of theirs."
        ),
    )
    person_age_months = serializers.SerializerMethodField(
        help_text=(
            "The whole months its person had lived on the photo's capture "
            "date, in the caller's time zone; null without a person, a "
            "birthday on the contact or a capture date, or for a photo taken "
            "before the birth."
        )
    )
    crop_url = serializers.SerializerMethodField()

    class Meta:
        model = Face
        fields = [
            "uuid",
            "media",
            "box",
            "quality",
            "cluster",
            "person",
            "person_age_months",
            "assignment",
            "crop_url",
            "timestamp",
        ]
        read_only_fields = ["uuid", "quality", "assignment", "timestamp"]
        extra_kwargs = {
            "timestamp": {
                "help_text": (
                    "Seconds into the video of the frame the face was taken "
                    "from; null for a photo."
                ),
            },
        }

    def get_crop_url(self, face) -> str | None:
        return _crop_url(face.pk)

    def get_person_age_months(self, face) -> int | None:
        # `taken_at` comes from `views.faces._faces`.
        if face.person is None or face.taken_at is None:
            return None
        day = localdate_or_utc(face.taken_at, self._caller_timezone)
        return age_in_months(face.person.birthday, day)

    @cached_property
    def _caller_timezone(self):
        # Once per answer: a list serializes every face through one child.
        return get_user_timezone(self.context["request"].user)

    def to_representation(self, face):
        # `person_visible` comes from `queries.with_person_flag`.
        named = face.cluster_id is not None and face.person_visible
        face.person = face.cluster.person if named else None
        return super().to_representation(face)

    def validate(self, attrs):
        for name in ("cluster", "person"):
            if name in attrs and attrs[name] is None:
                raise serializers.ValidationError(
                    {name: [_("To say a face is not this person, reject it.")]}
                )
        if "cluster" in attrs and "person" in attrs:
            raise serializers.ValidationError(
                {"person": [_("Give either a cluster or a person, not both.")]}
            )
        return attrs


class FaceAssignSerializer(serializers.Serializer):
    cluster = serializers.UUIDField(
        required=False, help_text="These faces are this cluster's person."
    )
    person = serializers.UUIDField(
        required=False, help_text="These faces are this contact."
    )

    def validate(self, data):
        if len(data) != 1:
            raise serializers.ValidationError(
                _("Give exactly one of cluster and person.")
            )
        return data


class SkippedSerializer(serializers.Serializer):
    uuid = serializers.UUIDField()
    reason = serializers.CharField(
        help_text=(
            "`unavailable` (the row cannot take this any more), "
            "`already_in_photo` (the person is already in that photo) or "
            "`no_face` (the contact has no face in the library yet)."
        )
    )


class FaceBatchResultSerializer(serializers.Serializer):
    changed = FaceSerializer(many=True)
    skipped = SkippedSerializer(many=True)
    undo_token = serializers.CharField(
        allow_null=True,
        help_text="Puts every changed face back as it was, for a few minutes.",
    )
    cluster = FaceClusterSerializer(
        allow_null=True, help_text="The cluster the batch started, when it did."
    )


class UndoSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=64)


class FaceStatusSerializer(serializers.Serializer):
    is_enabled = serializers.BooleanField(
        help_text="Whether face grouping is on for the caller."
    )
    total = serializers.IntegerField(help_text="Photos and videos to analyze.")
    analyzed = serializers.IntegerField()


class FacePersonSerializer(serializers.Serializer):
    """A contact as the People view of the library shows one: every cluster
    the caller named after them, together."""

    uuid = serializers.UUIDField()
    name = serializers.CharField()
    photo_count = serializers.IntegerField()
    cover_url = serializers.CharField(allow_null=True)
    clusters = UuidSummarySerializer(many=True)
    is_hidden = serializers.BooleanField(
        help_text="Hidden only when every one of their clusters is."
    )


class FacePersonQuerySerializer(serializers.Serializer):
    q = serializers.CharField(
        required=False,
        allow_blank=True,
        help_text=(
            "Every contact the caller can see whose name matches, those with "
            "no cluster yet included."
        ),
    )
    include_contacts = serializers.BooleanField(
        required=False,
        default=False,
        help_text="Without q, lists the other contacts after the named people.",
    )


# --- appearances -------------------------------------------------------------------


class AppearanceSerializer(ApiModelSerializer):
    media = UuidSummarySerializer(source="file", read_only=True)
    box = FaceBoxSerializer(source="*", read_only=True)
    person = PersonSummarySerializer(read_only=True, allow_null=True)
    suggested_person = PersonSummarySerializer(read_only=True, allow_null=True)
    is_hidden = serializers.BooleanField(source="hidden", read_only=True)
    crop_url = serializers.SerializerMethodField()

    class Meta:
        model = Appearance
        fields = [
            "uuid",
            "media",
            "box",
            "person",
            "suggested_person",
            "is_hidden",
            "crop_url",
        ]

    def get_crop_url(self, appearance) -> str:
        return reverse("photos-appearance-crop", kwargs={"uuid": appearance.pk})

    def to_representation(self, appearance):
        # The two flags come from `queries.with_person_flags`.
        data = super().to_representation(appearance)
        if not appearance.person_visible:
            data["person"] = None
        if not appearance.suggested_person_visible:
            data["suggested_person"] = None
        return data


class AppearancePersonSerializer(serializers.Serializer):
    person = serializers.UUIDField(
        help_text=(
            "confirm: the person the review suggested; reject: the person the "
            "review asked about, or the one they were said to be; assign: the "
            "contact these people are, whose face is in the library."
        )
    )


class AppearanceBatchResultSerializer(serializers.Serializer):
    changed = AppearanceSerializer(many=True)
    skipped = SkippedSerializer(many=True)
    undo_token = serializers.CharField(allow_null=True)
