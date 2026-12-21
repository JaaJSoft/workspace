"""Access helpers for the photo library.

The library is a way of reading files the user can already open, so access is
the files module's: every queryset here starts from a ``files.queries`` helper
or from ``FileShare.objects.reaching``.

A *scope* picks which of those files the library reads: ``MINE`` (the
default, the user's personal files), ``SHARED`` (files other people shared
with the user, their groups or their projects), ``ALL`` (every file the user
can open), or a ``Group`` instance for that group's folder alone.

Albums are a way in of their own. Their members (the owner, and whoever a
share reaches) see the items each contributor vouches for, the files the
contributor could share in Files anyway, plus any item they can open
themselves. An item whose file went to the trash, was quarantined, or that
nobody in reach may pass on drops out of the album instead of leaking
through it. Album-scoped endpoints serve those files, never ``files.queries``.

Faces and their clusters are the user's own and only ever in their personal
photos and videos (see services/face_analysis.py); the helpers at the end
narrow them to the files the library still shows.

What the user hid (``HiddenFile``: photos, videos, and whole folders) is out
of every helper here, albums and faces included, unless one is asked for it
with ``hidden=True``: the Hidden view is the only way back to it.

What the user's blur preference blurs (files/sensitivity.py) stays in, blurred
on screen, unless a helper is asked ``blurred=False`` to leave it out (the
Hide preference of the Photos pages) or ``blurred=True`` for it alone.
"""

from django.contrib.auth import get_user_model
from django.db.models import (
    BooleanField,
    Case,
    Count,
    Exists,
    F,
    Max,
    Min,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
    Window,
)
from django.db.models.functions import Lower, RowNumber, StrIndex
from django.db.models.lookups import Exact

from workspace.files.models import File, FileTag, Tag
from workspace.files.queries import (
    accessible_file_ids,
    get_permissions_bulk,
    reachable_hits,
    reads_full_path,
    shared_files_qs,
    user_files_qs,
    user_group_files_qs,
)
from workspace.files.sensitivity import blur_from, blur_preference
from workspace.files.services.scanning.policy import exclude_blocked
from workspace.people.queries import user_persons
from workspace.photos.models import (
    Album,
    AlbumItem,
    AlbumShare,
    Appearance,
    Face,
    FaceCluster,
    HiddenFile,
    MediaItem,
)
from workspace.photos.services.analysis import library_candidates
from workspace.photos.services.face_preferences import faces_enabled
from workspace.projects.models import Project
from workspace.projects.queries import project_users

User = get_user_model()

MINE = "mine"
SHARED = "shared"
ALL = "all"

# Album roles, lowest first. The owner of a personal album, and every member
# of a group album's group, hold OWNER; shares grant the three others.
VIEWER = AlbumShare.Role.VIEWER.value
CONTRIBUTOR = AlbumShare.Role.CONTRIBUTOR.value
MANAGER = AlbumShare.Role.MANAGER.value
OWNER = "owner"
ROLE_RANK = {VIEWER: 0, CONTRIBUTOR: 1, MANAGER: 2, OWNER: 3}


def _media(files):
    """The photos and videos of *files*, quarantined ones excluded."""
    return exclude_blocked(library_candidates(files))


def _hidden_q(user):
    """The files *user* hid from their library, as a condition on ``File``:
    those they hid one by one, and everything under a folder they hid.

    Folder paths only name a node within one tree, so a folder hides what
    shares its path prefix *and* its tree: the owner's personal files for a
    personal folder, the group's for a group one. The path test is no LIKE:
    a ``%`` or ``_`` in a folder name is matched literally, and SQLite's LIKE
    ignores case.

    The hidden folders are read here, once. A correlated subquery over them
    let SQLite's planner walk every folder of the tree for each file it
    tested: seconds per query on a large library, with nothing hidden.
    """
    hidden = HiddenFile.objects.filter(owner=user)
    condition = Q(Exists(hidden.filter(file_id=OuterRef("pk"))))
    # The folders ``hidden_entries`` lists, so each one can be shown again:
    # one of a group the user left hides nothing.
    folders = (
        hidden.filter(file__node_type=File.NodeType.FOLDER)
        .filter(
            Q(file__group__isnull=True, file__owner=user)
            | Q(file__group__in=user.groups.all())
        )
        .exclude(file__path="")
        .values_list("file__path", "file__owner_id", "file__group_id")
    )
    for path, owner_id, group_id in folders:
        if group_id is None:
            tree = Q(group__isnull=True, owner_id=owner_id)
        else:
            tree = Q(group_id=group_id)
        condition |= tree & Q(Exact(StrIndex("path", Value(f"{path}/")), 1))
    return condition


def _visibility(user, files, hidden):
    """*files* the user hid when *hidden*, those they did not when it is
    False, and both when it is None."""
    if hidden is None:
        return files
    if hidden:
        return files.filter(_hidden_q(user))
    return files.exclude(_hidden_q(user))


def blurred_q(user):
    """What *user*'s blur preference blurs, as a condition on ``File``; None
    when it blurs nothing."""
    threshold = blur_from(blur_preference(user))
    if threshold is None:
        return None
    return Q(media_item__sensitive_level__gte=threshold)


def with_blur(user, files, blurred):
    """*files* that *user*'s blur preference blurs when *blurred*, those it
    does not when it is False, and both when it is None."""
    if blurred is None:
        return files
    condition = blurred_q(user)
    if condition is None:
        return files.none() if blurred else files
    return files.filter(condition) if blurred else files.exclude(condition)


def with_hidden_flag(user, files):
    """*files* carrying ``is_hidden``: hidden by *user* on their own, or
    through a folder they hid around them."""
    # A Case, not the bare condition: comparing the null group of a personal
    # file with a hidden group folder is unknown to SQL, and a null flag is
    # neither hidden nor visible to a filter.
    return files.annotate(
        is_hidden=Case(
            When(_hidden_q(user), then=Value(True)),
            default=Value(False),
            output_field=BooleanField(),
        )
    )


def _scoped_media(user, scope, hidden=False):
    if scope == MINE:
        files = user_files_qs(user)
    elif scope == SHARED:
        # Sharing with someone is file-only, so the share rows are the whole
        # answer: no folder to descend into.
        files = shared_files_qs(user).exclude(owner=user)
    elif scope == ALL:
        files = File.objects.filter(
            pk__in=accessible_file_ids(user, include_deleted=False)
        )
    else:
        # Narrowed from the user's own groups, so a group they left, or never
        # joined, reads as empty rather than as someone else's folder.
        files = user_group_files_qs(user).filter(group=scope)
    return _visibility(user, _media(files), hidden)


def library_files(user, scope=MINE, *, hidden=False, blurred=None):
    """The analyzed photos and videos in *scope*, as live ``File`` rows.

    Trashed files drop out through the files helpers and come back on
    restore: their MediaItem row is left alone the whole time. So do hidden
    ones, unless *hidden* asks for them alone (True) or along with the rest
    (None). *blurred* narrows to what the blur preference blurs (``with_blur``).

    ``ALL`` reads everything the user can open before anything narrows it:
    for a list. A request about files it names asks ``library_among``.
    """
    return with_blur(
        user,
        _scoped_media(user, scope, hidden).filter(media_item__isnull=False),
        blurred,
    )


def library_hits(user, *, mine=False):
    """``library_files(user, ALL)`` for a full-text search, or the personal
    library with *mine*: access is asked of each match (``reachable_hits``)
    instead of listing everything the user can open."""
    media = _media(reachable_hits(user, mine=mine))
    return _visibility(user, media, hidden=False).filter(media_item__isnull=False)


def in_capture_order(user, scope, files):
    """*files*, the library of *scope* or most of it, for a read in capture
    order: a page of the timeline.

    One's own library and a group's are named on their MediaItem rows too,
    which carry their file's tree: the tree and the capture dates are then
    in one index, and a page is read from it in order, the library unsorted.
    The files still decide what is in scope, so a row a move has not reached
    yet is in neither library. The other scopes have no index of their own.

    Not for a library narrowed to a few photos (favorites, a tag, a person):
    those are found from what narrows them, and SQLite, offered this index,
    walks it past every other photo.
    """
    if scope == MINE:
        return files.filter(media_item__owner=user, media_item__group__isnull=True)
    if scope in (SHARED, ALL):
        return files
    return files.filter(media_item__group=scope)


def _named_media(uuids):
    """The analyzed photos and videos among *uuids*, trashed ones included."""
    return _media(File.objects.filter(pk__in=uuids)).filter(media_item__isnull=False)


def _opened(user, files, *, own_tree=False):
    """The rows of *files*, read by the keys a request names, that are out
    of the trash and *user* can open; with *own_tree*, those of their own
    tree and of their groups' alone, which leaves out what was shared.

    The trash is tested on the rows read: tested in SQL, a long list of keys
    has SQLite plan the query from the ``deleted_at`` index and walk every
    live file of the instance.
    """
    nodes = [node for node in files if node.deleted_at is None]
    permissions = get_permissions_bulk(user, nodes)

    def allowed(permission):
        return reads_full_path(permission) if own_tree else permission is not None

    return [node for node in nodes if allowed(permissions[node.pk])]


def library_among(user, uuids, *, hidden=False):
    """``library_files(user, ALL, hidden=hidden)`` among *uuids*, in no order.

    The access of the files named is checked one by one, never by listing
    everything the user can open.
    """
    opened = [node.pk for node in _opened(user, _named_media(uuids))]
    return _visibility(user, File.objects.filter(pk__in=opened), hidden)


def unanalyzed_count(user, scope=MINE):
    """How many photos and videos in *scope* are still waiting for a MediaItem row.

    Quarantined files never get one, so counting them would announce an
    analysis that is not coming.
    """
    return (
        _scoped_media(user, scope)
        .filter(media_item__isnull=True)
        .exclude(content="")
        .exclude(content__isnull=True)
        .count()
    )


def library_tags(user, scope=MINE, *, blurred=None):
    """The user's tags carried by at least one photo in *scope*, by name, each
    with its ``photo_count``, as a list.

    Counted tag by tag, each tagged file looked up in the library by its key:
    joining the tags to the library read every photo of the scope, however
    few carry a tag. A tag no photo carries is dropped here: dropped in SQL,
    every tag would be counted twice.
    """
    in_library = library_files(user, scope, blurred=blurred).filter(
        pk=OuterRef("file_id")
    )
    photo_count = (
        FileTag.objects.filter(tag=OuterRef("pk"))
        .filter(Exists(in_library))
        .order_by()
        .values("tag")
        .annotate(count=Count("pk"))
        .values("count")
    )
    tags = (
        Tag.objects.filter(owner=user)
        .annotate(photo_count=Subquery(photo_count))
        .order_by(Lower("name"))
    )
    return [tag for tag in tags if tag.photo_count]


def library_groups(user):
    """The user's groups whose folder holds at least one photo, by name.

    Asked group by group: listed for all their groups at once, SQLite plans
    the photos from the ``deleted_at`` index and walks every live file of the
    instance.
    """
    group_photos = _visibility(
        user,
        _media(user_group_files_qs(user).filter(group_id=OuterRef("pk"))),
        hidden=False,
    ).filter(media_item__isnull=False)
    return user.groups.filter(Exists(group_photos)).order_by(Lower("name"))


def has_shared_photos(user):
    """True when someone shared at least one photo with the user."""
    return library_files(user, SHARED).exists()


def hideable_among(user, uuids):
    """What *user* may hide among *uuids*, as live ``File`` rows in no order:
    the photos and videos they can open, and the folders of their own tree
    and of their groups'.

    Only the files named are checked, so it costs what the request names,
    never the size of the user's library.
    """
    named = File.objects.filter(pk__in=uuids)
    # A folder that reached them through a share is someone else's to arrange.
    folders = named.filter(node_type=File.NodeType.FOLDER)
    return [
        *_opened(user, library_candidates(named)),
        *_opened(user, folders, own_tree=True),
    ]


def hidden_entries(user, *, files=None, node_type=None):
    """What *user* hid from their library and can still open: photos, videos
    and folders, as ``HiddenFile`` rows by path. A folder in the trash, or in
    a group they left, hides nothing from them and is left out.

    Starts from the user's own rows, those of *files* (ids) or of one
    *node_type* when given, and checks their files alone.
    """
    hidden = HiddenFile.objects.filter(owner=user)
    if files is not None:
        hidden = hidden.filter(file_id__in=files)
    if node_type is not None:
        hidden = hidden.filter(file__node_type=node_type)
    kept = [node.pk for node in hideable_among(user, hidden.values("file_id"))]
    return (
        HiddenFile.objects.filter(owner=user, file_id__in=kept)
        .select_related("file__group")
        .order_by(Lower("file__path"), Lower("file__name"), "pk")
    )


def media_among(user, uuids):
    """The analyzed photos and videos among *uuids* that *user* can open,
    what they hid included, each carrying ``is_hidden``: checked one by one."""
    return with_hidden_flag(user, library_among(user, uuids, hidden=None))


def media_type_counts(files):
    """How many photos and how many videos *files* holds, as a dict."""
    return files.aggregate(
        photos=Count("pk", filter=Q(media_item__media_type=MediaItem.MediaType.PHOTO)),
        videos=Count("pk", filter=Q(media_item__media_type=MediaItem.MediaType.VIDEO)),
    )


def _own_albums_q(user):
    """The albums *user* holds without being invited: their personal ones
    and their groups'."""
    return Q(owner=user, group__isnull=True) | Q(group__in=user.groups.values("pk"))


def user_albums(user):
    """The albums *user* can open: their own, their groups', and those
    shared with them, their groups or their projects."""
    return Album.objects.filter(
        _own_albums_q(user)
        | Q(pk__in=AlbumShare.objects.reaching(user).values("album_id"))
    )


def own_albums(user):
    """The albums *user* holds: their personal ones and their groups'."""
    return Album.objects.filter(_own_albums_q(user))


def shared_albums(user):
    """The albums shared with *user* that are not already theirs."""
    return Album.objects.filter(
        pk__in=AlbumShare.objects.reaching(user).values("album_id")
    ).exclude(_own_albums_q(user))


def highest_role(roles):
    """The highest of *roles*, or None when there are none."""
    return max(roles, key=ROLE_RANK.__getitem__, default=None)


def get_album_role(user, album):
    """*user*'s role in *album* (``OWNER``, ``MANAGER``, ``CONTRIBUTOR`` or
    ``VIEWER``), or None when they cannot open it."""
    if album.group_id is None:
        if album.owner_id == user.pk:
            return OWNER
    elif user.groups.filter(pk=album.group_id).exists():
        return OWNER
    return highest_role(
        AlbumShare.objects.reaching(user)
        .filter(album=album)
        .values_list("role", flat=True)
    )


def album_roles(user, albums):
    """*user*'s role in each of *albums*, keyed by album uuid, in a few
    queries whatever their number.

    Albums out of reach are absent rather than mapped to None.
    """
    group_ids = set(user.groups.values_list("pk", flat=True))
    roles = {}
    invited = []
    for album in albums:
        if album.group_id is None and album.owner_id == user.pk:
            roles[album.uuid] = OWNER
        elif album.group_id is not None and album.group_id in group_ids:
            roles[album.uuid] = OWNER
        else:
            invited.append(album.uuid)
    if invited:
        shares = (
            AlbumShare.objects.reaching(user)
            .filter(album_id__in=invited)
            .values_list("album_id", "role")
        )
        for album_id, role in shares:
            roles[album_id] = highest_role([role, roles.get(album_id, role)])
    return roles


def direct_share_album_ids(user, albums):
    """The uuids among *albums* shared with *user* by name: the ones they
    can leave. A share with one of their groups or projects is not theirs
    to give up."""
    return set(
        AlbumShare.objects.filter(album__in=albums, shared_with=user).values_list(
            "album_id", flat=True
        )
    )


def reachable_album(user, album_uuid):
    """The album *user* can open under that uuid, or None.

    A caller getting None answers 404 without saying whether the album does
    not exist or is someone else's.
    """
    return user_albums(user).filter(uuid=album_uuid).first()


def album_members(album):
    """The active users who can open *album*: its owner (every member of its
    group for a group album) and everyone a share reaches."""
    shares = AlbumShare.objects.filter(album=album)
    if album.group_id is None:
        holders = Q(pk=album.owner_id)
    else:
        holders = Q(groups=album.group_id)
    members = User.objects.filter(
        holders
        | Q(pk__in=shares.values("shared_with"))
        | Q(groups__in=shares.values("shared_with_group")),
        is_active=True,
    )
    ids = set(members.values_list("pk", flat=True))
    for project in Project.objects.filter(pk__in=shares.values("shared_with_project")):
        ids.update(user.pk for user in project_users(project))
    return User.objects.filter(pk__in=ids, is_active=True)


def _live_media():
    """Every analyzed photo and video still out of the trash, quarantined
    ones excluded."""
    return _media(File.objects.filter(deleted_at__isnull=True)).filter(
        media_item__isnull=False
    )


def _items_among(media):
    """Album items whose file is one of *media*, as a condition on
    ``AlbumItem``.

    Asked item by item, the file looked up by its key. As ``file_id__in``,
    SQLite lists *media* before reading a single item, from the
    ``deleted_at`` index or a scan of every file: the cost of every photo of
    every user of the instance, for an album of ten. Narrowing the list to
    the albums' items does not change that plan.
    """
    return Exists(media.filter(pk=OuterRef("file_id")))


def vouched_items_q():
    """Album items whose contributor can still share the file in Files: it
    is theirs, or it sits in a group of theirs.

    Those are the items an album shows every member and every link: adding a
    file one can share is sharing it. A file someone else shared with the
    contributor is not theirs to pass on, and a file that changed hands, or
    whose contributor left its group or lost their account, stops being
    vouched for.
    """
    group_member = User.groups.through.objects.filter(
        user_id=OuterRef("added_by_id"), group_id=OuterRef("file__group_id")
    )
    return Q(added_by__isnull=False) & (
        Q(file__group__isnull=True, file__owner_id=F("added_by_id"))
        | Exists(group_member)
    )


def visible_album_items(user, albums, *, blurred=None):
    """The items of *albums* whose file *user* can see there.

    A member sees every item its contributor vouches for (``vouched_items_q``),
    plus those they can open through Files anyway. Trashed and quarantined
    files drop out, and what *user* hid from their library stays hidden.
    *blurred* narrows to what the blur preference blurs (``with_blur``).
    """
    media = with_blur(user, _visibility(user, _live_media(), hidden=False), blurred)
    return AlbumItem.objects.filter(_items_among(media), album__in=albums).filter(
        vouched_items_q()
        | Q(file_id__in=accessible_file_ids(user, include_deleted=False))
    )


def visible_item_ids(user, album, file_ids):
    """The ids among *file_ids* of the items of *album* that *user* sees.

    What a write on items works from: an item out of sight must answer like
    a file the album does not hold, or the answer would confirm it is there.
    ``visible_album_items`` asked of the files named alone: those that are
    not vouched for are checked one by one, never by listing everything the
    user can open.
    """
    media = _visibility(user, _named_media(file_ids), hidden=False)
    # The trash is tested on the rows, as in ``_opened``.
    live = {node.pk: node for node in media if node.deleted_at is None}
    items = AlbumItem.objects.filter(album=album, file_id__in=list(live))
    vouched = set(items.filter(vouched_items_q()).values_list("file_id", flat=True))
    others = [
        live[pk] for pk in items.values_list("file_id", flat=True) if pk not in vouched
    ]
    return vouched | {node.pk for node in _opened(user, others)}


def album_files(user, album, *, blurred=None):
    """The album's photos and videos *user* can see, as live ``File`` rows.

    Empty for an album the user cannot open.
    """
    if get_album_role(user, album) is None:
        return File.objects.none()
    return File.objects.filter(
        pk__in=visible_album_items(user, [album], blurred=blurred).values("file_id")
    )


def contributable_among(user, uuids):
    """The photos and videos among *uuids* that *user* may add to an album as
    an invited member: their own and their groups', the files they can vouch
    for. In no order."""
    mine = _opened(user, _named_media(uuids), own_tree=True)
    return _visibility(
        user, File.objects.filter(pk__in=[node.pk for node in mine]), hidden=False
    )


def link_items(album):
    """The items of *album* its public links show: the vouched ones alone,
    whoever opens them."""
    return AlbumItem.objects.filter(album=album).filter(
        _items_among(_live_media()), vouched_items_q()
    )


def link_files(album):
    """``link_items`` as live ``File`` rows."""
    return File.objects.filter(pk__in=link_items(album).values("file_id"))


def _summaries(albums, items):
    """``{"count": int, "cover_id": uuid | None}`` per album of *albums*,
    counting *items* alone. See ``album_summaries``."""
    summaries = {album.uuid: {"count": 0, "cover_id": None} for album in albums}
    if not albums:
        return summaries
    for row in items.order_by().values("album_id").annotate(count=Count("pk")):
        summaries[row["album_id"]]["count"] = row["count"]

    chosen = {album.uuid: album.cover_id for album in albums if album.cover_id}
    if chosen:
        visible_covers = set(
            items.filter(album__cover_id=F("file_id")).values_list(
                "album_id", flat=True
            )
        )
        for album_id in visible_covers:
            summaries[album_id]["cover_id"] = chosen[album_id]

    missing = [uuid for uuid, s in summaries.items() if s["cover_id"] is None]
    if missing:
        latest = (
            items.filter(album_id__in=missing)
            .annotate(
                rank=Window(
                    RowNumber(),
                    partition_by=F("album_id"),
                    order_by=[F("added_at").desc(), F("uuid").desc()],
                )
            )
            .filter(rank=1)
            .values_list("album_id", "file_id")
        )
        for album_id, file_id in latest:
            summaries[album_id]["cover_id"] = file_id
    return summaries


def album_summaries(user, albums, *, blurred=None):
    """What a listing shows of each album, keyed by album uuid.

    Each value is ``{"count": int, "cover_id": uuid | None}``. The cover is
    the one the album names while it is an item the viewer can see, and the
    most recently added visible item otherwise; None for an album showing
    nothing. Three queries whatever the number of albums.
    """
    albums = list(albums)
    return _summaries(
        albums, visible_album_items(user, [a.uuid for a in albums], blurred=blurred)
    )


def album_date_range(files):
    """The earliest and latest capture dates of *files*, as ``(first, last)``."""
    bounds = files.aggregate(
        first=Min("media_item__taken_at"), last=Max("media_item__taken_at")
    )
    return bounds["first"], bounds["last"]


def user_face_clusters(user, *, blurred=None):
    """The user's face clusters, with ``photo_count``: live photos only, those
    *blurred* asks for (``with_blur``), and
    ``person_visible``: whether the user can still see the contact a cluster
    is named after (read the name through ``cluster_person``).

    Empty while face grouping is off for the user, whatever rows a pending
    purge has not reached yet.
    """
    clusters = FaceCluster.objects.filter(owner=user)
    if not faces_enabled(user):
        clusters = clusters.none()
    live = Q(faces__file__in=library_files(user, blurred=blurred).values("pk"))
    return clusters.annotate(
        photo_count=Count("faces", filter=live),
        person_visible=Exists(user_persons(user).filter(pk=OuterRef("person_id"))),
    )


def named_face_clusters(user):
    """The user's clusters named after a contact they can see."""
    return user_face_clusters(user).filter(person_visible=True)


def unnamed_face_clusters(user):
    """The user's clusters named after nobody they can see."""
    return user_face_clusters(user).filter(person_visible=False)


def cluster_person(cluster):
    """The contact a cluster of ``user_face_clusters`` is named after, or None.

    A contact is checked when a cluster is named after it, but it can move to
    an address book the cluster's owner is not in, or stay in a group they
    left. The link is kept - it comes back if they regain the contact - but
    until then the cluster is unnamed to them: no name, no avatar to write.
    """
    return cluster.person if cluster.person_visible else None


def user_faces(user):
    """The faces the user may see and correct: those of their live photos."""
    if not faces_enabled(user):
        return Face.objects.none()
    return Face.objects.filter(owner=user, file__in=library_files(user).values("pk"))


def with_person_flag(user, faces):
    """*faces* with their cluster, carrying ``person_visible``: whether
    *user* can still see the contact that cluster is named after."""
    return faces.select_related("cluster__person").annotate(
        person_visible=Exists(
            user_persons(user).filter(pk=OuterRef("cluster__person_id"))
        )
    )


def with_person_flags(user, appearances):
    """*appearances* with their contacts, carrying ``person_visible`` and
    ``suggested_person_visible``: whether *user* can still see each of them.

    As for a cluster (``cluster_person``), the link outlives the contact
    moving to a book the user is not in, but it names nobody to them.
    """
    visible = user_persons(user)
    return appearances.select_related("person", "suggested_person").annotate(
        person_visible=Exists(visible.filter(pk=OuterRef("person_id"))),
        suggested_person_visible=Exists(
            visible.filter(pk=OuterRef("suggested_person_id"))
        ),
    )


def user_appearances(user):
    """The people found by their body the user may see and answer for: those
    of their live photos."""
    if not faces_enabled(user):
        return Appearance.objects.none()
    return Appearance.objects.filter(
        owner=user, file__in=library_files(user).values("pk")
    )


def confirmed_appearance_files(user, person):
    """The ids of the user's photos where they said a person found by their
    body is *person*, as a subquery."""
    return user_appearances(user).filter(person=person, hidden=False).values("file_id")


def cluster_photos(user, cluster):
    """The live photos of the user's library holding a face of *cluster*."""
    return library_files(user).filter(faces__cluster=cluster)


def person_photos(user, person):
    """The live photos of the user's library showing *person*, through any
    of the user's clusters named after them. Another user's clusters of the
    same contact are theirs alone."""
    faces = Face.objects.filter(
        cluster__in=user_face_clusters(user).filter(person=person).values("pk")
    ).values("file_id")
    return library_files(user).filter(
        Q(pk__in=faces) | Q(pk__in=confirmed_appearance_files(user, person))
    )


def has_photos_of_person(user, person):
    """Whether *person* is in any photo of the user's library, face grouping on."""
    return faces_enabled(user) and person_photos(user, person).exists()


def face_progress(user):
    """How far the analysis of the user's photos and videos has come, as a dict."""
    from workspace.photos.services.face_analysis import (
        face_candidates,
        pending_faces_qs,
    )

    total = exclude_blocked(face_candidates(user_files_qs(user))).with_blob().count()
    pending = (
        pending_faces_qs().filter(owner=user).count() if faces_enabled(user) else total
    )
    return {"total": total, "analyzed": total - pending}
