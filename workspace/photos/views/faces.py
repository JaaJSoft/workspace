"""Face grouping: the clusters of faces found in the caller's photos, the
faces themselves, and the people they are named after.

Every endpoint answers 503 on a server without face grouping. For a user who
has it off, lists are empty and single faces or clusters are not found: the
rows a pending purge has not reached yet are not theirs to see any more.
"""

from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import F
from django.db.models.functions import Lower
from django.http import FileResponse, Http404
from django.urls import reverse
from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListAPIView,
    ListCreateAPIView,
    RetrieveUpdateAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict, Gone
from workspace.common.mixins import CacheControlMixin
from workspace.common.serializers import UNREACHABLE, UNREACHABLE_ROW
from workspace.common.text import fold_text
from workspace.common.views import AvailableActionsView, BatchView
from workspace.people.queries import reachable_person, user_persons

from ..actions import FaceActionRegistry
from ..filters import ClusterFilter, FaceFilter
from ..models import Face, FaceCluster
from ..queries import face_progress, user_face_clusters, user_faces, with_person_flag
from ..serializers import (
    FaceAssignSerializer,
    FaceBatchResultSerializer,
    FaceClusterCreateSerializer,
    FaceClusterMergeSerializer,
    FaceClusterReviewSerializer,
    FaceClusterSerializer,
    FacePersonQuerySerializer,
    FacePersonSerializer,
    FaceSerializer,
    FaceStatusSerializer,
    UndoSerializer,
)
from ..services import face_batches, face_corrections, face_people
from ..services.face_preferences import faces_enabled
from ..services.undo_tokens import UndoExpired
from .context import require_faces

_WEBP = {200: OpenApiResponse(description="A WebP image.")}


def unknown(field, uuid, *, within=None):
    """The refusal of a request naming a row that is not there, or not the
    caller's to see: the two read the same. *within* names the object of the
    body the field sits in (the ``data`` of a batch)."""
    refusal = {field: [UNREACHABLE]}
    return ValidationError({within: refusal} if within else refusal)


def correction(fn, *args, **kwargs):
    """Run a correction, a refusal of the current state answered 409.

    Literal messages, never the exception's own text: what reaches the
    client is decided here.
    """
    try:
        return fn(*args, **kwargs)
    except face_corrections.PhotoAlreadyInCluster:
        raise Conflict(
            _("Another face of this photo is already in that group.")
        ) from None
    except face_corrections.CoverNotInCluster:
        raise ValidationError(
            {"cover": [_("The cover must be one of the group's faces.")]}
        ) from None
    except face_people.NoCover:
        raise Conflict(_("This person has no face picture to use yet.")) from None
    except face_people.Unnamed:
        raise Conflict(_("Name this group after a contact first.")) from None


def contact(user, uuid, *, within=None):
    """The contact *uuid* names, when the user can see it."""
    person = reachable_person(user, uuid)
    if person is None:
        raise unknown("person", uuid, within=within)
    return person


class FacesMixin:
    """Every view of face grouping: nothing to answer on a server without it."""

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        require_faces()


def _clusters(user):
    return (
        user_face_clusters(user)
        .select_related("person")
        .order_by("-photo_count", "-face_count", "created_at", "uuid")
    )


def _faces(user):
    return (
        with_person_flag(user, user_faces(user))
        .annotate(taken_at=F("file__media_item__taken_at"))
        .order_by("file_id", "box_x", "uuid")
    )


# --- clusters ----------------------------------------------------------------------


@extend_schema(tags=["Photos - Faces"])
@extend_schema_view(
    get=extend_schema(
        summary="List face clusters",
        description=(
            "The people the grouping found in the caller's photos, those in "
            "the most photos first."
        ),
    ),
    post=extend_schema(
        summary="Start a cluster from a face",
        description=(
            "The face is someone who has no cluster yet: it moves to a new "
            "one, confirmed."
        ),
        request=FaceClusterCreateSerializer,
        responses={201: FaceClusterSerializer},
    ),
)
class FaceClusterListView(FacesMixin, ListCreateAPIView):
    queryset = FaceCluster.objects.none()
    serializer_class = FaceClusterSerializer
    filterset_class = ClusterFilter

    def get_queryset(self):
        return _clusters(self.request.user)

    def create(self, request, *args, **kwargs):
        body = FaceClusterCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        face = user_faces(request.user).filter(pk=body.validated_data["face"]).first()
        if face is None:
            raise unknown("face", body.validated_data["face"])
        cluster = correction(face_corrections.start_cluster, face)
        created = self.get_queryset().get(pk=cluster.pk)
        return Response(
            self.get_serializer(created).data, status=status.HTTP_201_CREATED
        )


@extend_schema(tags=["Photos - Faces"])
@extend_schema_view(
    get=extend_schema(summary="Get a face cluster"),
    patch=extend_schema(
        summary="Name a face cluster, hide it or pick its cover",
        description=(
            "Named after someone already in each of its photos, the cluster "
            "is folded into theirs and is gone: the answer is then the "
            "cluster of that person, under its own uuid."
        ),
    ),
    delete=extend_schema(
        summary="Ungroup a face cluster",
        description=(
            "The cluster goes, and its faces stay out of automatic grouping "
            "until the caller places them."
        ),
    ),
)
class FaceClusterDetailView(FacesMixin, RetrieveUpdateDestroyAPIView):
    queryset = FaceCluster.objects.none()
    serializer_class = FaceClusterSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return _clusters(self.request.user)

    def perform_update(self, serializer):
        cluster = serializer.instance
        changes = serializer.validated_data
        # A refused correction takes the others back with it.
        with transaction.atomic():
            if "hidden" in changes:
                face_corrections.set_hidden(cluster, changes["hidden"])
            if "cover" in changes:
                correction(face_corrections.set_cover, cluster, changes["cover"])
            if "person" in changes:
                correction(face_people.link_cluster, cluster, changes["person"])
        # Re-read: ``person_visible`` was computed for the name it had.
        clusters = self.get_queryset()
        kept = clusters.filter(pk=cluster.pk).first()
        if kept is None:
            # Naming folded every face away, and the emptied cluster went.
            kept = clusters.filter(person=changes["person"]).first()
        if kept is None:
            raise Http404
        serializer.instance = kept

    def perform_destroy(self, cluster):
        face_corrections.ungroup(cluster)


class _ClusterActionView(FacesMixin, GenericAPIView):
    queryset = FaceCluster.objects.none()
    lookup_field = "uuid"

    def get_queryset(self):
        return _clusters(self.request.user)


@extend_schema(tags=["Photos - Faces"])
class FaceClusterMergeView(_ClusterActionView):
    serializer_class = FaceClusterMergeSerializer

    @extend_schema(
        summary="Merge clusters into this one",
        description=(
            "409 when they are named after different people and `person` does "
            "not say which name to keep: `persons` lists them. 400 on `person` "
            "when there is no such choice to make and none carries that name."
        ),
        responses={200: FaceClusterSerializer},
    )
    def post(self, request, *args, **kwargs):
        target = self.get_object()
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        asked = list(dict.fromkeys(body.validated_data["clusters"]))
        sources = {
            c.pk: c for c in user_face_clusters(request.user).filter(pk__in=asked)
        }
        missing = [uuid for uuid in asked if uuid not in sources]
        if missing:
            raise ValidationError(
                {"clusters": [UNREACHABLE_ROW % {"uuid": uuid} for uuid in missing]}
            )
        try:
            face_corrections.merge_clusters(
                target,
                [sources[uuid] for uuid in asked],
                person_id=body.validated_data.get("person"),
            )
        except face_corrections.PersonsDiffer as exc:
            names = user_persons(request.user).filter(pk__in=exc.person_ids)
            raise Conflict(
                {
                    "detail": _(
                        "These are named after different people: pick the name to keep."
                    ),
                    "persons": [
                        {"uuid": str(p.pk), "name": p.display_name} for p in names
                    ],
                }
            ) from None
        except face_corrections.PersonNotAmongThem:
            raise ValidationError(
                {"person": [_("None of these groups is named after this person.")]}
            ) from None
        return Response(FaceClusterSerializer(self.get_object()).data)


@extend_schema(tags=["Photos - Faces"])
class FaceClusterReviewView(_ClusterActionView):
    serializer_class = FaceClusterReviewSerializer

    @extend_schema(
        summary="Confirm or reject faces of this cluster",
        description=(
            "Settles several faces at once. A face no longer in the cluster "
            "is left as it is. Rejected faces leave automatic grouping, as "
            "with a reject."
        ),
        responses={204: None},
    )
    def post(self, request, *args, **kwargs):
        cluster = self.get_object()
        body = self.get_serializer(data=request.data)
        body.is_valid(raise_exception=True)
        face_corrections.review_cluster(cluster, **body.validated_data)
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Photos - Faces"])
class FaceClusterAvatarView(_ClusterActionView):
    @extend_schema(
        summary="Use the cover as the contact's photo",
        description="Gives the cluster's contact its cover face as their People avatar.",
        request=None,
        responses={204: None},
    )
    def post(self, request, *args, **kwargs):
        correction(face_people.use_cover_as_avatar, request.user, self.get_object())
        return Response(status=status.HTTP_204_NO_CONTENT)


# --- faces -------------------------------------------------------------------------


@extend_schema(tags=["Photos - Faces"])
@extend_schema_view(
    get=extend_schema(
        summary="List faces",
        description="The faces found in the caller's photos, by photo.",
    )
)
class FaceListView(FacesMixin, ListAPIView):
    queryset = Face.objects.none()
    serializer_class = FaceSerializer
    filterset_class = FaceFilter

    def get_queryset(self):
        return _faces(self.request.user)


@extend_schema(tags=["Photos - Faces"])
@extend_schema_view(
    get=extend_schema(summary="Get a face"),
    patch=extend_schema(
        summary="Say whose face this is",
        description=(
            "`cluster` puts the face in that cluster, `person` in that "
            "contact's closest one: either confirms it. 409 when another face "
            "of the photo is already that person."
        ),
    ),
)
class FaceDetailView(FacesMixin, RetrieveUpdateAPIView):
    queryset = Face.objects.none()
    serializer_class = FaceSerializer
    lookup_field = "uuid"
    http_method_names = ["get", "patch", "head", "options"]

    def get_queryset(self):
        return _faces(self.request.user)

    def perform_update(self, serializer):
        face = serializer.instance
        changes = serializer.validated_data
        if "cluster" in changes:
            correction(face_corrections.confirm_face, face, changes["cluster"])
        elif "person" in changes:
            correction(face_people.assign_face_to_person, face, changes["person"])
        serializer.instance = self.get_queryset().get(pk=face.pk)


class _FaceActionView(FacesMixin, GenericAPIView):
    queryset = Face.objects.none()
    serializer_class = FaceSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return _faces(self.request.user)

    def answer(self, face):
        return Response(self.get_serializer(self.get_queryset().get(pk=face.pk)).data)


@extend_schema(tags=["Photos - Faces"])
class FaceRejectView(_FaceActionView):
    @extend_schema(
        summary="Say a face is not the person of its cluster",
        description="It leaves the cluster, and automatic grouping with it.",
        request=None,
    )
    def post(self, request, *args, **kwargs):
        face = self.get_object()
        if face.cluster_id is None:
            raise Conflict(_("The face is in no group."))
        if not face_corrections.reject_face(face):
            raise Conflict(_("The face has left that group since."))
        return self.answer(face)


@extend_schema(tags=["Photos - Faces"])
class FaceConfirmView(_FaceActionView):
    @extend_schema(
        summary="Say a face is the person of its cluster",
        description="It is pinned there: grouping no longer moves it.",
        request=None,
    )
    def post(self, request, *args, **kwargs):
        face = self.get_object()
        if face.cluster is None:
            raise Conflict(_("The face is in no group."))
        correction(face_corrections.confirm_face, face, face.cluster)
        return self.answer(face)


def stored_webp_response(name):
    """The WebP stored under *name*, or a 404 when the row has none or its
    blob is gone."""
    if not name:
        raise Http404
    try:
        handle = default_storage.open(name, "rb")
    except FileNotFoundError:
        raise Http404 from None
    return FileResponse(handle, content_type="image/webp")


@extend_schema(tags=["Photos - Faces"])
class FaceCropView(FacesMixin, CacheControlMixin, APIView):
    """The square WebP of a face.

    A face's crop never changes (a new analysis makes new faces), so the
    browser may keep it; private, as it is somebody's face.
    """

    cache_max_age = 7 * 24 * 3600

    @extend_schema(summary="Get a face crop", responses=_WEBP)
    def get(self, request, uuid):
        crop = (
            user_faces(request.user)
            .filter(pk=uuid)
            .values_list("crop", flat=True)
            .first()
        )
        return stored_webp_response(crop)


@extend_schema(
    tags=["Photos - Faces"], summary="Get the corrections available on faces"
)
class FaceAvailableActionsView(FacesMixin, AvailableActionsView):
    def get_available_actions(self, uuids):
        user = self.request.user
        return {
            face.pk: FaceActionRegistry.get_available_actions(user, face)
            for face in user_faces(user).filter(pk__in=uuids)
        }


@extend_schema(tags=["Photos - Faces"])
class FaceBatchView(FacesMixin, BatchView):
    """One correction applied to a selection of faces.

    A review, so it is not all or nothing: a face that cannot take the
    correction is skipped with a reason, and the others go through. One
    unknown uuid still refuses the whole request. `split` says the faces are
    someone new, not named yet: they start a cluster of their own.
    """

    queryset = Face.objects.none()
    serializer_class = FaceSerializer
    batch_name = "Face"
    batch_answer = FaceBatchResultSerializer
    batch_actions = {
        face_batches.CONFIRM: None,
        face_batches.REJECT: None,
        face_batches.HIDE: None,
        face_batches.UNHIDE: None,
        face_batches.ASSIGN: FaceAssignSerializer,
        "split": None,
    }

    def get_queryset(self):
        return user_faces(self.request.user).select_related("cluster")

    def _apply(self, action, faces, target=None):
        user = self.request.user
        result = face_batches.apply(user, action, faces, target)
        changed = _faces(user).in_bulk(result.done)
        cluster = None
        if result.cluster is not None:
            cluster = _clusters(user).filter(pk=result.cluster.pk).first()
        return {
            "changed": [changed[pk] for pk in result.done if pk in changed],
            "skipped": [
                {"uuid": pk, "reason": reason} for pk, reason in result.skipped
            ],
            "undo_token": result.undo,
            "cluster": cluster,
        }

    def perform_confirm(self, faces, data):
        return self._apply(face_batches.CONFIRM, faces)

    def perform_reject(self, faces, data):
        return self._apply(face_batches.REJECT, faces)

    def perform_hide(self, faces, data):
        return self._apply(face_batches.HIDE, faces)

    def perform_unhide(self, faces, data):
        return self._apply(face_batches.UNHIDE, faces)

    def perform_split(self, faces, data):
        target = face_batches.Target(new_cluster=True)
        return self._apply(face_batches.ASSIGN, faces, target)

    def perform_assign(self, faces, data):
        user = self.request.user
        if "cluster" in data:
            cluster = user_face_clusters(user).filter(pk=data["cluster"]).first()
            if cluster is None:
                raise unknown("cluster", data["cluster"], within="data")
            target = face_batches.Target(cluster=cluster)
        else:
            person = contact(user, data["person"], within="data")
            target = face_batches.Target(person=person)
        return self._apply(face_batches.ASSIGN, faces, target)


@extend_schema(tags=["Photos - Faces"])
class FaceUndoView(FacesMixin, APIView):
    @extend_schema(
        summary="Undo a correction of several faces",
        description=(
            "Answers the faces put back. 410 once the few minutes of the "
            "token have passed."
        ),
        request=UndoSerializer,
        responses={200: FaceSerializer(many=True)},
    )
    def post(self, request):
        body = UndoSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            restored = face_batches.undo(request.user, body.validated_data["token"])
        except UndoExpired:
            raise Gone(_("Too late to undo.")) from None
        faces = _faces(request.user).filter(pk__in=restored)
        return Response(
            FaceSerializer(faces, many=True, context={"request": request}).data
        )


@extend_schema(tags=["Photos - Faces"])
class FaceStatusView(FacesMixin, GenericAPIView):
    serializer_class = FaceStatusSerializer
    pagination_class = None

    @extend_schema(summary="Whether face grouping is on, and how far it has come")
    def get(self, request):
        status_ = {
            "is_enabled": faces_enabled(request.user),
            **face_progress(request.user),
        }
        return Response(self.get_serializer(status_).data)


# --- people ------------------------------------------------------------------------

_PERSON_SEARCH_LIMIT = 20
_CONTACT_LIST_LIMIT = 50


def _person_row(person, card=None):
    cover = card.cover_cluster.cover_id if card and card.cover_cluster else None
    return {
        "uuid": person.pk,
        "name": person.display_name,
        "photo_count": card.photo_count if card else 0,
        "cover_url": (
            reverse("photos-face-crop", kwargs={"uuid": cover}) if cover else None
        ),
        "clusters": list(card.clusters) if card else [],
        "is_hidden": card.hidden if card else False,
    }


@extend_schema(tags=["Photos - Faces"])
class FacePersonListView(FacesMixin, APIView):
    """The contacts the caller's face clusters are named after.

    With ``q``, every contact the caller can see whose name matches, those
    with no cluster yet included: what a "this is..." picker offers. With
    ``include_contacts`` and no query, the other contacts follow the named
    people, by name: a picker opened empty is a list to click in.
    """

    @extend_schema(
        summary="List the people found in the caller's photos",
        parameters=[FacePersonQuerySerializer],
        responses=FacePersonSerializer(many=True),
    )
    def get(self, request):
        asked = FacePersonQuerySerializer(data=request.query_params)
        asked.is_valid(raise_exception=True)
        user = request.user
        cards = {
            card.person.pk: card for card in face_people.person_cards(_clusters(user))
        }
        query = fold_text(asked.validated_data.get("q", "").strip())
        if query:
            matches = user_persons(user).filter(search_text__contains=query)[
                :_PERSON_SEARCH_LIMIT
            ]
            rows = [_person_row(p, cards.get(p.pk)) for p in matches]
            rows.sort(key=lambda r: (-r["photo_count"], r["name"].lower()))
        else:
            rows = [_person_row(card.person, card) for card in cards.values()]
            if asked.validated_data["include_contacts"]:
                others = (
                    user_persons(user)
                    .exclude(pk__in=list(cards))
                    .order_by(Lower("display_name"), "uuid")[:_CONTACT_LIST_LIMIT]
                )
                rows += [_person_row(p) for p in others]
        return Response(FacePersonSerializer(rows, many=True).data)
