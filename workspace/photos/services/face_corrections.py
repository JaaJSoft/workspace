"""What a user can correct in the grouping of their faces.

Every correction is recorded on the faces it touches (``assignment``,
``rejected_cluster``), which is what keeps the next clustering run from
undoing it. The caller has already checked the cluster or face is the
user's (see queries.py).

The grouping never puts one person twice in a photo, but a photo may show
someone twice all the same (a collage, a mirror, a card made of several
pictures) and a video's tracking may split one person in two. So a
correction that puts a person in a photo or video already showing them is
never refused: the newcomer is folded into the face already them (see
fold_face).

The corrections of one face take a ``touched`` set: given one, they add the
clusters to refresh to it instead of refreshing them, so a batch refreshes
each cluster once rather than once per face.

A correction that judges the face as the user saw it - rejecting it from the
cluster it was in, hiding it, unhiding it - applies only while the face is
still in that state, and returns whether it did: a clustering run or another
correction may have moved it since, and the user said nothing about where
it is now.
"""

from django.db import IntegrityError, transaction
from django.db.models import Exists, F, Q
from django.utils import timezone

from workspace.people.queries import user_persons

from ..models import Face, FaceCluster
from .face_followups import faces_left, faces_settled, names_changed
from .face_grouping import refresh_clusters


class CorrectionError(ValueError):
    """A correction that cannot apply. Each kind is its own subclass, so a
    caller answers with its own wording rather than the exception's text."""


class PhotoAlreadyInCluster(CorrectionError):
    """Another face of the same photo got into the target cluster meanwhile."""


class CoverNotInCluster(CorrectionError):
    """The face chosen as cover is not one of the cluster's."""


class PersonsDiffer(CorrectionError):
    """The clusters to merge are named after different people, and the
    caller did not say which name the merged cluster keeps."""

    def __init__(self, person_ids):
        super().__init__()
        self.person_ids = sorted(person_ids, key=str)


class PersonNotAmongThem(CorrectionError):
    """The name asked for a merged cluster is carried by none of the clusters
    to merge, as far as their owner can see."""


def same_person_faces(face, cluster):
    """The other faces of *face*'s photo already *cluster*'s person: one in
    that cluster, or in another cluster of the same person."""
    same_person = Q(cluster=cluster)
    if cluster.person_id is not None:
        same_person |= Q(cluster__person_id=cluster.person_id)
    return Face.objects.filter(same_person, file_id=face.file_id).exclude(pk=face.pk)


def _refresh(cluster_ids, touched):
    cluster_ids = set(cluster_ids) - {None}
    if touched is None:
        refresh_clusters(cluster_ids)
    else:
        touched.update(cluster_ids)


def _cover_keeper(clusters, person_id):
    """The cluster whose cover the merged one shows: among those already
    carrying the kept name, the one whose cover the user picked last, else
    the first (the target when it qualifies)."""
    named = [c for c in clusters if c.person_id == person_id] or clusters
    chosen = [c for c in named if c.cover_chosen_at is not None]
    return max(chosen, key=lambda c: c.cover_chosen_at) if chosen else named[0]


def _kept_name(clusters, person_id):
    """The contact the merge of *clusters* (the target first) is named after.

    Only the names their owner can see compete or can be asked for with
    *person_id*. A link to a contact out of their reach reads as no name: it
    is kept when nothing else names the clusters, the target's first.
    """
    linked = list(
        dict.fromkeys(c.person_id for c in clusters if c.person_id is not None)
    )
    visible = set(
        user_persons(clusters[0].owner)
        .filter(pk__in=linked)
        .values_list("pk", flat=True)
    )
    if person_id in visible:
        return person_id
    if len(visible) > 1:
        raise PersonsDiffer(visible)
    if person_id is not None:
        raise PersonNotAmongThem
    return next(iter([*visible, *linked]), None)


def merge_clusters(target, sources, *, person_id=None):
    """Move every face of *sources* into *target*, then delete *sources*.

    A photo already in *target*, or in another cluster of the person the
    merged cluster ends up named after, keeps its face there; the source's
    face of that photo is folded into it (see fold_face). So is a face of
    *target* itself, when the merge gives it a person already in that photo.

    The merged cluster shows the cover of the cluster that carried the kept
    name, so merging a stranger into someone never swaps their face; that
    cover's face wins its photo over the target's.

    When the clusters are named after different people, *person_id* says
    which one the merged cluster keeps; without it the merge is refused. A
    name their owner can no longer see is no such conflict (see _kept_name).

    A face the user took out of a source is rejected from *target* from then
    on, which holds the faces they took it from.
    """
    sources = [cluster for cluster in sources if cluster.pk != target.pk]
    person_id = _kept_name([target, *sources], person_id)
    keeper = _cover_keeper([target, *sources], person_id)
    cover_id = keeper.cover_id
    merged = {target.pk, *(cluster.pk for cluster in sources)}
    with transaction.atomic():
        same_person = (
            FaceCluster.objects.filter(person_id=person_id).exclude(pk__in=merged)
            if person_id is not None
            else FaceCluster.objects.none()
        )
        same_person_files = set(
            Face.objects.filter(cluster__in=same_person).values_list(
                "file_id", flat=True
            )
        )
        if target.person_id != person_id:
            # The target takes a name it did not have: its faces of a photo
            # that person is already in are folded, as the sources' are below.
            Face.objects.filter(cluster=target, file_id__in=same_person_files).update(
                cluster=None, assignment=Face.Assignment.DUPLICATE
            )
        if keeper is not target and cover_id is not None:
            Face.objects.filter(
                cluster=target,
                file_id__in=Face.objects.filter(pk=cover_id).values("file_id"),
            ).update(cluster=None, assignment=Face.Assignment.DUPLICATE)
        taken = same_person_files | set(
            Face.objects.filter(cluster=target).values_list("file_id", flat=True)
        )
        faces = list(
            Face.objects.filter(cluster__in=sources)
            .order_by("-assignment", "-quality")
            .select_for_update()
        )
        # The cover first, so no other face of its photo takes its place.
        faces.sort(key=lambda face: face.pk != cover_id)
        for face in faces:
            if face.file_id in taken:
                face.cluster = None
                face.assignment = Face.Assignment.DUPLICATE
            else:
                face.cluster = target
                taken.add(face.file_id)
            face.save(update_fields=["cluster", "assignment"])
        Face.objects.filter(rejected_cluster__in=sources).exclude(
            cluster=target
        ).update(rejected_cluster=target)
        FaceCluster.objects.filter(pk__in=[cluster.pk for cluster in sources]).delete()
        changed = []
        if target.person_id != person_id:
            target.person_id = person_id
            changed.append("person")
        if keeper is not target:
            target.cover_id = cover_id
            target.cover_chosen_at = keeper.cover_chosen_at
            changed += ["cover", "cover_chosen_at"]
        if changed:
            target.save(update_fields=[*changed, "updated_at"])
        names_changed(target.owner_id)
    refresh_clusters([target.pk])


def set_hidden(cluster, hidden):
    cluster.hidden = hidden
    cluster.save(update_fields=["hidden", "updated_at"])
    names_changed(cluster.owner_id)


def ungroup(cluster):
    """Delete *cluster*; its faces leave automatic grouping for good.

    Without that, the next clustering run would rebuild the same cluster
    from the same faces.
    """
    with transaction.atomic():
        Face.objects.filter(cluster=cluster).update(
            cluster=None, assignment=Face.Assignment.REJECTED, rejected_cluster=None
        )
        cluster.delete()
        names_changed(cluster.owner_id)


def reject_face(face, *, touched=None):
    """Not this person: take *face* out of its cluster, for good."""
    previous = face.cluster_id
    if previous is None:
        return False
    left = Face.objects.filter(pk=face.pk, cluster_id=previous).update(
        cluster=None, assignment=Face.Assignment.REJECTED, rejected_cluster=previous
    )
    if not left:
        return False
    face.cluster = None
    face.assignment = Face.Assignment.REJECTED
    face.rejected_cluster_id = previous
    _refresh([previous], touched)
    faces_left(face.owner_id, previous, [face.pk])
    return True


def fold_face(face, *, touched=None):
    """Another face of *face*'s photo or video is already this person: the
    same person seen twice. *face* leaves its cluster and the faces waiting
    for a person; the other one stands for them in the photo."""
    previous = face.cluster_id
    face.cluster = None
    face.assignment = Face.Assignment.DUPLICATE
    face.save(update_fields=["cluster", "assignment"])
    _refresh([previous], touched)


def hide_face(face, *, touched=None):
    """Nobody to name: *face* leaves its cluster and grouping until unhidden.

    The cluster it leaves is remembered as rejected, so unhiding it never
    puts it straight back where the user took it from.
    """
    previous = face.cluster_id
    rejected = previous if previous is not None else face.rejected_cluster_id
    hidden = (
        Face.objects.filter(pk=face.pk, cluster_id=previous)
        .exclude(assignment=Face.Assignment.HIDDEN)
        .update(
            cluster=None, assignment=Face.Assignment.HIDDEN, rejected_cluster=rejected
        )
    )
    if not hidden:
        return False
    face.cluster = None
    face.assignment = Face.Assignment.HIDDEN
    face.rejected_cluster_id = rejected
    _refresh([previous], touched)
    faces_left(face.owner_id, previous, [face.pk])
    return True


def unhide_face(face):
    """Back among the faces waiting for a person; grouping may place it again."""
    unhidden = Face.objects.filter(
        pk=face.pk, assignment=Face.Assignment.HIDDEN
    ).update(assignment=Face.Assignment.AUTO)
    if not unhidden:
        return False
    face.assignment = Face.Assignment.AUTO
    faces_settled(face.owner_id, [face.pk])
    return True


def review_cluster(cluster, *, confirmed=(), rejected=()):
    """Confirm the *confirmed* faces in *cluster*, reject the *rejected* ones.

    Only faces still in *cluster* move: one a clustering run or another
    correction took elsewhere since the user looked is left where it is.
    """
    faces = Face.objects.filter(cluster=cluster)
    with transaction.atomic():
        confirmed = list(faces.filter(pk__in=confirmed).values_list("pk", flat=True))
        rejected = list(faces.filter(pk__in=rejected).values_list("pk", flat=True))
        faces.filter(pk__in=confirmed).update(assignment=Face.Assignment.CONFIRMED)
        # The SET clauses read the row as it was: rejected_cluster takes the
        # cluster the face is leaving.
        faces.filter(pk__in=rejected).update(
            rejected_cluster=F("cluster"),
            cluster=None,
            assignment=Face.Assignment.REJECTED,
        )
        if confirmed:
            faces_settled(cluster.owner_id, confirmed)
        if rejected:
            faces_left(cluster.owner_id, cluster.pk, rejected)
    if confirmed or rejected:
        refresh_clusters([cluster.pk])


@transaction.atomic
def confirm_face(face, cluster, *, touched=None):
    """This is X: pin *face* in *cluster*, wherever it was - or, in a photo
    already showing X, fold it into the face that is."""
    previous = face.cluster_id
    # Before the refresh: it deletes the cluster the face leaves empty.
    faces_left(face.owner_id, previous, [face.pk], destination=cluster)
    if same_person_faces(face, cluster).exists():
        fold_face(face, touched=touched)
        return
    face.cluster = cluster
    face.assignment = Face.Assignment.CONFIRMED
    if face.rejected_cluster_id == cluster.pk:
        face.rejected_cluster = None
    try:
        with transaction.atomic():
            face.save(update_fields=["cluster", "assignment", "rejected_cluster"])
    except IntegrityError as exc:
        raise PhotoAlreadyInCluster() from exc
    _refresh({cluster.pk, previous}, touched)


def start_cluster(face, person=None, *, touched=None):
    """This is someone new, or *person* in a new look: a cluster of its own
    for *face*, confirmed."""
    with transaction.atomic():
        cluster = FaceCluster.objects.create(owner_id=face.owner_id, person=person)
        confirm_face(face, cluster, touched=touched)
    return cluster


def set_cover(cluster, face):
    """Show *face* for *cluster* - provided it is one of the cluster's faces
    when the cover is written, not only when the caller loaded it."""
    now = timezone.now()
    still_in_cluster = Face.objects.filter(pk=face.pk, cluster_id=cluster.pk)
    chosen = (
        FaceCluster.objects.filter(pk=cluster.pk)
        .filter(Exists(still_in_cluster))
        .update(cover=face, cover_chosen_at=now, updated_at=now)
    )
    if not chosen:
        raise CoverNotInCluster
    cluster.cover = face
    cluster.cover_chosen_at = now
    cluster.updated_at = now
