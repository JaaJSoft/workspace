from dataclasses import dataclass
from functools import partial
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import BadRequest
from django.db.models import F, Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import dateformat
from django.utils.cache import patch_cache_control
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext
from django.views.decorators.csrf import ensure_csrf_cookie

from workspace.common.booleans import is_truthy
from workspace.common.datetimes import localdate_or_utc
from workspace.common.prefetch import prefetchable
from workspace.common.uuids import parse_uuid_or_none
from workspace.files.models import File, Tag
from workspace.files.sensitivity import (
    DEFAULT_BLUR,
    blur_preference,
    sensitive_level,
)
from workspace.files.services.filetype import get_viewer_by_slug
from workspace.files.services.thumbnails.versions import versioned_thumbnail_url
from workspace.files.ui.viewers import (
    ViewerRegistry,
    render_viewer_panel,
    veil_sensitive,
)
from workspace.notifications.services.notifications import mark_source_read
from workspace.people.queries import reachable_person
from workspace.people.services.ages import age_in_months, age_label
from workspace.photos.models import Album, AlbumShare, Appearance, Face, MediaItem
from workspace.photos.queries import (
    ALL,
    MINE,
    OWNER,
    SHARED,
    album_date_range,
    album_files,
    album_members,
    cluster_person,
    confirmed_appearance_files,
    face_progress,
    get_album_role,
    has_shared_photos,
    hidden_entries,
    in_capture_order,
    library_files,
    library_groups,
    library_tags,
    link_files,
    media_type_counts,
    reachable_album,
    unanalyzed_count,
    user_face_clusters,
)
from workspace.photos.serializers import HiddenSerializer, ImportFolderSerializer
from workspace.photos.services.album_cards import (
    album_cards,
    own_album_cards,
    shared_album_cards,
)
from workspace.photos.services.album_links import find_link, has_access, record_view
from workspace.photos.services.album_sharing import share_role_choices
from workspace.photos.services.analysis import library_extensions
from workspace.photos.services.appearance_review import (
    outfit_suggestions,
    person_silhouettes,
)
from workspace.photos.services.embedding.registry import embeddings_available
from workspace.photos.services.face_people import person_cards
from workspace.photos.services.face_preferences import faces_available, faces_enabled
from workspace.photos.services.face_review import (
    ALL_FACES,
    CONFIRMED,
    TO_CHECK,
    ReviewReads,
    doubtful_faces,
    hidden_faces,
    person_faces,
    unassigned_groups,
    unnamed_count,
    unnamed_queue,
)
from workspace.photos.services.import_folder import import_folder, import_folder_data
from workspace.photos.services.library_map import (
    in_area,
    in_period,
    located,
    month_token,
    parse_area,
    parse_month,
)
from workspace.photos.services.location_map import map_available, tile_server
from workspace.photos.services.photo_embeddings import (
    MAX_QUERY_LENGTH,
    QueryEmbeddingUnavailable,
    embedded_media_types,
)
from workspace.photos.services.preferences import (
    ALL_TYPES,
    GROUP_SCOPE_PREFIX,
    default_media_type,
    default_scope_token,
    display_preferences,
    resolve_scope,
    show_hidden,
    show_map,
    shown_blurred,
)
from workspace.photos.services.silhouettes import silhouette_groups
from workspace.photos.services.similarity import (
    search_by_description,
    similar_photos,
)
from workspace.photos.services.timeline import (
    START,
    UNDATED,
    library_counts,
    manual_page,
    mark_album_tiles,
    mark_tile_actions,
    newer_page,
    parse_cursor,
    parse_date_position,
    parse_manual_cursor,
    parse_recent_cursor,
    recent_page,
    recent_span,
    timeline_page,
    timeline_span,
    with_album_fields,
    with_timeline_fields,
)
from workspace.users.services.settings import (
    get_setting,
    get_user_timezone,
)

# Tile width in px at each step of the size slider, the ``photos`` /
# ``tile_size`` setting (1 to 5, as the Files mosaic). Phones keep three
# tiles a row whatever the step.
TILE_WIDTHS = (96, 120, 144, 192, 256)
DEFAULT_TILE_SIZE = 3


def _tile_size(user):
    """The user's slider step; anything malformed falls back to the default."""
    size = get_setting(user, "photos", "tile_size", default=DEFAULT_TILE_SIZE)
    if isinstance(size, bool) or not isinstance(size, int):
        return DEFAULT_TILE_SIZE
    return size if 1 <= size <= len(TILE_WIDTHS) else DEFAULT_TILE_SIZE


def _tile_width(user):
    return TILE_WIDTHS[_tile_size(user) - 1]


@dataclass(frozen=True)
class _Defaults:
    """What the listing shows when the URL names no library or no media type:
    the user's preferences. A URL spells out only what differs from them."""

    scope: str
    media_type: object = None


def _defaults(user):
    return _Defaults(default_scope_token(user), default_media_type(user))


def _scope(request, defaults):
    """The library ``?scope=`` asks for, else the user's default one.

    404 on a group the user is not in. A default group the user has left
    falls back to their own photos instead: the preference is not the URL.
    """
    raw = request.GET.get("scope", "")
    if not raw:
        return resolve_scope(request.user, defaults.scope) or MINE
    scope = resolve_scope(request.user, raw)
    if scope is None:
        raise Http404
    return scope


def _view_scope(request, defaults, who, hidden):
    """The library a timeline reads. Faces are only ever found in the user's
    personal photos; what they hid may be anywhere they can open."""
    if who is not None:
        return MINE
    if hidden:
        return ALL
    return _scope(request, defaults)


def _scope_token(scope):
    if isinstance(scope, str):
        return scope
    return f"{GROUP_SCOPE_PREFIX}{scope.pk}"


def _scope_params(scope, defaults):
    token = _scope_token(scope)
    return {} if token == defaults.scope else {"scope": token}


def _media_type(request, defaults):
    """The media type ``?type=`` asks for: None for both kinds.

    No ``?type=`` is the user's default media type, ``?type=all`` both kinds.
    400 on a ``?type=`` that is none of ``all``, ``photo`` and ``video``.
    """
    raw_type = request.GET.get("type", "")
    if not raw_type:
        return defaults.media_type
    if raw_type == ALL_TYPES:
        return None
    if raw_type in MediaItem.MediaType.values:
        return MediaItem.MediaType(raw_type)
    raise BadRequest("Invalid media type.")


def _filters(request, defaults):
    """The active filters as ``(favorites, media_type, tag)``.

    No ``?type=`` is the user's default media type, ``?type=all`` both kinds.
    404 on a tag not the user's, 400 on a ``?type=`` that is none of
    ``all``, ``photo`` and ``video``.
    """
    favorites = is_truthy(request.GET.get("favorites"))
    media_type = _media_type(request, defaults)
    tag = None
    if request.GET.get("tag"):
        tag_uuid = parse_uuid_or_none(request.GET["tag"])
        if tag_uuid is not None:
            tag = Tag.objects.filter(owner=request.user, uuid=tag_uuid).first()
        if tag is None:
            raise Http404
    return favorites, media_type, tag


@dataclass(frozen=True)
class _Who:
    """Whom a timeline is narrowed to: a named person, through every one of
    the user's clusters named after them, or one unnamed cluster."""

    clusters: tuple
    person: object = None

    @property
    def params(self):
        if self.person is not None:
            return {"person": str(self.person.pk)}
        return {"cluster": str(self.clusters[0].pk)}


def _who(request):
    """The ``?person=`` or ``?cluster=`` of the request, or None for neither.

    404 on a contact the user cannot see or whose face is in none of their
    clusters, and on a cluster not theirs.
    """
    clusters = user_face_clusters(request.user).select_related("person")
    if request.GET.get("person"):
        person_uuid = parse_uuid_or_none(request.GET["person"])
        person = (
            reachable_person(request.user, person_uuid)
            if person_uuid is not None
            else None
        )
        named = tuple(clusters.filter(person=person)) if person is not None else ()
        if not named:
            raise Http404
        return _Who(clusters=named, person=person)
    if request.GET.get("cluster"):
        cluster_uuid = parse_uuid_or_none(request.GET["cluster"])
        cluster = (
            clusters.filter(pk=cluster_uuid).first()
            if cluster_uuid is not None
            else None
        )
        if cluster is None:
            raise Http404
        return _Who(clusters=(cluster,))
    return None


def _filtered_library(user, scope, favorites, tag, who=None, hidden=False):
    """The library in *scope* narrowed by the sidebar view, every media type,
    without what the Hide preference leaves out.

    *hidden* swaps the library for what the user hid from it.
    """
    files = library_files(user, scope, hidden=hidden, blurred=shown_blurred(user))
    if favorites:
        files = files.filter(favorites__owner=user)
    if tag is not None:
        files = files.filter(file_tags__tag=tag)
    if who is not None:
        shown = Q(
            pk__in=Face.objects.filter(cluster__in=[c.pk for c in who.clusters]).values(
                "file_id"
            )
        )
        if who.person is not None:
            # And the photos where the user said someone found by their body
            # is them.
            shown |= Q(pk__in=confirmed_appearance_files(user, who.person))
        files = files.filter(shown)
    return files


def _of_type(files, media_type):
    if media_type is None:
        return files
    return files.filter(media_item__media_type=media_type)


def _paged(user, scope, files, favorites, tag, who, hidden, recent):
    """*files*, the view's, as a page of the timeline is cut from them:
    read in capture order from an index when the view is a whole library.
    A view that keeps a few photos of it, or sorts by upload date, is left
    as it is."""
    if recent or favorites or tag is not None or who is not None or hidden:
        return files
    return in_capture_order(user, scope, files)


def _view_filter_params(favorites, tag, who=None, hidden=False, recent=False):
    params = {}
    if hidden:
        params["hidden"] = "1"
    if recent:
        params["recent"] = "1"
    if favorites:
        params["favorites"] = "1"
    if tag is not None:
        params["tag"] = str(tag.uuid)
    if who is not None:
        params |= who.params
    return params


def _type_params(media_type, defaults):
    if media_type == defaults.media_type:
        return {}
    return {"type": media_type.value if media_type is not None else ALL_TYPES}


def _type_tabs(counts, media_type, params, defaults, page="photos_ui:index"):
    """The media type switcher: All, Photos, Videos.

    Hidden (empty) while the view holds a single kind, as there is nothing to
    narrow: it stays up once a type is picked, so the way back is always there.
    """
    if media_type is None and not (counts["photos"] and counts["videos"]):
        return []
    choices = [
        (None, pgettext("media type", "All"), _("Photos and videos"), "image-play"),
        (MediaItem.MediaType.PHOTO, _("Photos"), _("Photos only"), "image"),
        (MediaItem.MediaType.VIDEO, _("Videos"), _("Videos only"), "video"),
    ]
    return [
        {
            "label": label,
            "title": title,
            "icon": icon,
            "url": _url_with(params | _type_params(choice, defaults), page),
            "active": choice == media_type,
        }
        for choice, label, title, icon in choices
    ]


def _scope_tabs(user, scope, filter_params, defaults, page="photos_ui:index"):
    """The library switcher: Mine, All, Shared with me, then one tab per group.

    Shared with me and the groups only get a tab when they hold a photo. The
    bar is hidden (empty) while there is nothing to switch to: All would show
    the very same pictures as Mine.
    """
    groups = list(library_groups(user))
    if not isinstance(scope, str) and scope not in groups:
        groups.append(scope)
    shared = scope == SHARED or has_shared_photos(user)
    if not groups and not shared and scope == MINE:
        return []
    choices = [
        (MINE, pgettext("photos library", "Mine"), "user"),
        (ALL, pgettext("photos library", "All"), "layers"),
    ]
    if shared:
        choices.append((SHARED, _("Shared with me"), "share-2"))
    choices += [(group, group.name, "users") for group in groups]
    return [
        {
            "label": label,
            "icon": icon,
            "url": _url_with(_scope_params(choice, defaults) | filter_params, page),
            "active": choice == scope,
        }
        for choice, label, icon in choices
    ]


@dataclass(frozen=True)
class _Span:
    """A stretch of a listing its page let go as it scrolled away, asked
    again by the cursors of its two end photos, ``?first=`` and ``?last=``,
    and of the photo before it on the page, ``?follows=``, empty when it
    opens what the page holds."""

    first: str
    last: str
    follows: str

    def decoded(self, parse):
        """Its cursors read by *parse*, as ``(first, last, follows)`` with
        None for a span that follows nothing. ValueError on a cursor *parse*
        does not read."""
        follows = parse(self.follows) if self.follows else None
        return parse(self.first), parse(self.last), follows


def _span(request):
    """The span a request asks for, or None when it asks for a page."""
    if "last" not in request.GET:
        return None
    return _Span(
        first=request.GET.get("first", ""),
        last=request.GET["last"],
        follows=request.GET.get("follows", ""),
    )


def _dated_span(files, ends, tz, tiles, recent=False):
    """The span of *files* between *ends*, a ``_Span`` decoded: in the
    timeline's order, or with *recent* in Recently added's."""
    first, last, follows = ends
    read = recent_span if recent else timeline_span
    return read(files, first, last, tz, tiles, follows=follows)


def _paging(page, page_url, view_params=None):
    """The entries of *page* and the URLs of the pages after and above it,
    if any."""

    def url(key, cursor):
        if not cursor:
            return None
        return f"{page_url}?{urlencode((view_params or {}) | {key: cursor})}"

    return {
        "entries": page.entries,
        "next_url": url("cursor", page.next_cursor),
        "previous_url": url("newer", page.previous_cursor),
    }


def _spans(page, page_url, view_params=None):
    """What lets a grid drop the rows far from the screen and read them
    again: where it asks a span from, and on a span cut short, the cursor
    its rest starts at.

    Only for a listing in an order that stands still, shown to someone who
    may know when each photo was taken: a tile then carries its cursor, which
    is that instant. A hand-sorted album and a public link keep every row.
    """
    query = urlencode(view_params or {})
    return {
        "span_url": f"{page_url}?{query}" if query else page_url,
        "span_rest": page.rest,
    }


def _page_context(request, page, page_url, view_params=None):
    mark_tile_actions(page.photos, request.user)
    return (
        _paging(page, page_url, view_params)
        | _spans(page, page_url, view_params)
        | {"tile_width": _tile_width(request.user)}
    )


def _timeline_page_context(
    request,
    files,
    position,
    tz,
    view_params,
    recent=False,
    who=None,
    newer=False,
    ends=None,
):
    """A page of the timeline, or with *recent* of Recently added, whose
    *position* then comes from ``parse_recent_cursor``. With *newer*, the
    page of the timeline above *position* instead; with *ends*, a ``_Span``
    decoded, that stretch of it, whatever the position."""
    tiles = partial(with_timeline_fields, user=request.user)
    if ends is not None:
        page = _dated_span(files, ends, tz, tiles, recent)
    elif recent:
        page = recent_page(files, position, tz, tiles)
    else:
        paginate = newer_page if newer else timeline_page
        page = paginate(files, position, tz, tiles)
    if who is not None and who.person is not None:
        _mark_ages(page.entries, who.person.birthday)
    return _page_context(request, page, reverse("photos_ui:timeline"), view_params)


def _mark_ages(entries, birthday):
    """Set on each month header the ``age`` of the person whose page it is, on
    the newest day it heads; None when it cannot be told.

    Only a person's own page shows it: an age gives a birthday away, and
    there the viewer is reading a contact of theirs.
    """
    for entry in entries:
        if entry["kind"] == "month":
            months = age_in_months(birthday, entry["date"])
            entry["age"] = age_label(months) if months is not None else None


def _recent(request, who, hidden):
    """Whether ``?recent=1`` sorts the view by upload date. A person's
    timeline and the Hidden view keep their own order."""
    return who is None and not hidden and is_truthy(request.GET.get("recent"))


def _album_page(album, files, tiles, cursor, tz, span=None):
    """The first page of *album*'s *files* when *cursor* is None, else the
    one after it, in the album's sort mode; with *span*, that stretch of an
    album sorted by date instead. *tiles* prepares the files for display, as
    for ``timeline_page``; the album's own fields are added here.

    ValueError on a cursor that is not one of the album's sort mode, and on
    a span of an album sorted by hand, which has none.
    """

    def album_tiles(rows):
        return with_album_fields(tiles(rows), album)

    if album.sort_mode == Album.SortMode.MANUAL:
        if span is not None:
            raise ValueError("no span in a manual order")
        after = parse_manual_cursor(cursor) if cursor is not None else None
        return manual_page(album_tiles(files), after)
    if span is not None:
        return _dated_span(files, span.decoded(parse_cursor), tz, album_tiles)
    position = parse_cursor(cursor) if cursor is not None else START
    return timeline_page(files, position, tz, album_tiles)


def _album_page_context(request, album, role, files, cursor, tz, span=None):
    """The page of *album* after *cursor* (the first for None), or *span* of
    it, its tiles marked for the viewer's *role*
    (``timeline.mark_album_tiles``).

    ValueError on a cursor that is not one of the album's sort mode.
    """
    tiles = partial(with_timeline_fields, user=request.user)
    page = _album_page(album, files, tiles, cursor, tz, span)
    mark_album_tiles(page.photos, request.user, album, role)
    page_url = reverse("photos_ui:album_timeline", args=[album.uuid])
    manual = album.sort_mode == Album.SortMode.MANUAL
    return (
        _paging(page, page_url)
        | ({} if manual else _spans(page, page_url))
        | {"manual_order": manual, "tile_width": _tile_width(request.user)}
    )


def _sidebar_albums(user, active_album=None):
    """The sidebar's two album lists: the user's own, and the ones shared
    with them, counted and covered without what the Hide preference leaves out."""

    def items(cards):
        return [
            {
                "card": card,
                "url": reverse("photos_ui:album", args=[card.album.uuid]),
                "active": active_album is not None and card.album.pk == active_album.pk,
            }
            for card in cards
        ]

    blurred = shown_blurred(user)
    return {
        "albums": items(own_album_cards(user, blurred=blurred)),
        "shared_albums": items(shared_album_cards(user, blurred=blurred)),
    }


def _date_range_label(first, last, tz):
    """The capture dates an album spans, as "14 Jul - 2 Aug 2024"."""
    if first is None:
        return ""
    first = localdate_or_utc(first, tz)
    last = localdate_or_utc(last, tz)
    # Translators: Django date format of a day in an album's date range, e.g. "14 Jul 2024".
    day_format = pgettext("album date range format", "j M Y")
    if first == last:
        return dateformat.format(first, day_format)
    if first.year == last.year:
        # Translators: Django date format of the first day of an album's date
        # range within one year, e.g. "14 Jul" in "14 Jul - 2 Aug 2024".
        start_format = pgettext("album date range start format", "j M")
    else:
        start_format = day_format
    return _("%(start)s - %(end)s") % {
        "start": dateformat.format(first, start_format),
        "end": dateformat.format(last, day_format),
    }


def _count_label(counts, media_type):
    """What the listing holds, as "12 photos, 3 videos".

    A kind it holds none of, or that *media_type* filters out, is left out,
    unless both are.
    """
    if media_type == MediaItem.MediaType.PHOTO:
        counts = counts | {"videos": 0}
    elif media_type == MediaItem.MediaType.VIDEO:
        counts = counts | {"photos": 0}
    parts = []
    if counts["photos"]:
        parts.append(_photo_count(counts["photos"]))
    if counts["videos"]:
        parts.append(
            ngettext("%(count)s video", "%(count)s videos", counts["videos"])
            % {"count": counts["videos"]}
        )
    return ", ".join(parts) or _photo_count(0)


def _photo_count(count):
    return ngettext("%(count)s photo", "%(count)s photos", count) % {"count": count}


def _display_context(user):
    """What every listing needs to lay out and open its tiles."""
    tile_size = _tile_size(user)
    return {
        "tile": {"size": tile_size, "widths": TILE_WIDTHS},
        "tile_width": TILE_WIDTHS[tile_size - 1],
    }


def _url_with(params, page="photos_ui:index"):
    base = reverse(page)
    return f"{base}?{urlencode(params)}" if params else base


def _hidden_nav_context(user, active=False):
    """The sidebar's Hidden entry: offered while the preference is on, and
    on the Hidden view itself whatever it says, to show where the user is."""
    return {
        "hidden_url": _url_with({"hidden": "1"}),
        "show_hidden_nav": active or show_hidden(user),
    }


def _search_context(query=""):
    """The header's search by description, offered where the instance
    embeds its photos."""
    return {
        "embeddings_available": embeddings_available(),
        "search_query": query,
        "search_max_length": MAX_QUERY_LENGTH,
    }


def _faces_context(user):
    """What the shell needs to offer face grouping: the People entry, and
    whether the photo menus show their face rows."""
    return {
        "faces_available": faces_available(),
        "faces_enabled": faces_enabled(user),
        "people_url": reverse("photos_ui:people"),
    }


def _crop_url(face_id):
    return reverse("photos-face-crop", kwargs={"uuid": face_id}) if face_id else None


def _person_ref(person):
    query = urlencode({"person": person.pk})
    return {
        "uuid": str(person.pk),
        "name": person.display_name,
        "url": f"{reverse('people_ui:index')}?{query}",
        "has_avatar": person.has_avatar,
    }


def _cluster_card(cluster):
    """What a page shows of an unnamed cluster, or of one cluster alone."""
    return {
        "uuid": str(cluster.pk),
        "person": _person_ref(person) if (person := cluster_person(cluster)) else None,
        "clusters": [str(cluster.pk)],
        "hidden": cluster.hidden,
        "photo_count": cluster.photo_count,
        "cover_url": _crop_url(cluster.cover_id),
        "url": _url_with({"cluster": str(cluster.pk)}),
    }


def _person_card(card):
    """What a page shows of a named person: all their clusters, together.

    The cluster whose cover stands for the person comes first: it is the one
    whose cover "Use as contact photo" gives the contact.
    """
    ordered = [card.cover_cluster] + [
        c for c in card.clusters if c.pk != card.cover_cluster.pk
    ]
    return {
        "uuid": None,
        "person": _person_ref(card.person),
        "clusters": [str(c.pk) for c in ordered],
        "hidden": card.hidden,
        "photo_count": card.photo_count,
        "cover_url": _crop_url(card.cover_cluster.cover_id),
        "url": _url_with({"person": str(card.person.pk)}),
    }


def _who_card(who):
    if who.person is None:
        return _cluster_card(who.clusters[0])
    (card,) = person_cards(who.clusters)
    return _person_card(card)


def _scope_choices(user):
    """The libraries the timeline can open on, for the Preferences panel."""
    choices = [
        {"value": MINE, "label": _("My photos")},
        {"value": ALL, "label": pgettext("photos library", "All")},
        {"value": SHARED, "label": _("Shared with me")},
    ]
    choices += [
        {"value": _scope_token(group), "label": group.name}
        for group in user.groups.order_by("name")
    ]
    return choices


def _render_page(request, template, context):
    """A photos page, or on an alpine-ajax request its two swap targets alone.

    Every swap on these pages aims at #photos-nav, #photos-content or an
    element inside them, and the fragment always carries both: alpine-ajax
    hands a GET still in flight to every identical one, whatever targets each
    caller asked for.

    The fragment is never stored: back and forward reuse a stored response
    without revalidating it, and this one must never come back as a page.
    """
    swap = bool(request.headers.get("X-Alpine-Request"))
    # Every page's photo menus offer Similar photos where it can work.
    context.setdefault("embedded_media", embedded_media_types())
    # The sidebar's Map entry, swapped with every page.
    context["map_available"] = map_available()
    context.setdefault("map_url", reverse("photos_ui:map"))
    if swap:
        context["photos_shell"] = "photos/ui/swap.html"
    else:
        context["import_folder"] = ImportFolderSerializer(
            import_folder_data(request.user, import_folder(request.user))
        ).data
        context["library_extensions"] = library_extensions()
        context["photos_prefs"] = display_preferences(request.user)
        context["album_share_roles"] = share_role_choices()
        context["hidden_folders"] = HiddenSerializer(
            hidden_entries(request.user, node_type=File.NodeType.FOLDER), many=True
        ).data
        context["scope_choices"] = _scope_choices(request.user)
        context["map_server"] = tile_server()
    response = render(request, template, context)
    if swap:
        patch_cache_control(response, private=True, no_store=True)
    return response


@dataclass(frozen=True)
class _Ranking:
    """A listing ranked by likeness rather than by date."""

    title: str
    icon: str
    params: dict
    # Match rows, nearest first; None when the photo to compare with has no
    # embedding yet.
    matches: list | None
    empty_title: str
    empty_text: str
    error: str = ""


def _similar_ranking(request, scope, raw_uuid):
    source_uuid = parse_uuid_or_none(raw_uuid)
    source = (
        library_files(request.user, ALL).filter(pk=source_uuid).first()
        if source_uuid is not None
        else None
    )
    if source is None:
        raise Http404
    # Ranked among what the page shows, so its limits count no photo it hides.
    shown = library_files(request.user, scope, blurred=shown_blurred(request.user))
    matches = similar_photos(shown, source)
    is_video = source.media_item.media_type == MediaItem.MediaType.VIDEO
    if matches is None:
        empty_title = _("Not analyzed yet")
        if is_video:
            empty_text = _(
                "This video has not been analyzed yet. Similar photos show up "
                "once it has been, usually within the hour."
            )
        else:
            empty_text = _(
                "This photo has not been analyzed yet. Similar photos show up "
                "once it has been, usually within the hour."
            )
    else:
        empty_title = _("No similar photo")
        if is_video:
            empty_text = _("Nothing in this library looks like this video.")
        else:
            empty_text = _("Nothing in this library looks like this photo.")
    return _Ranking(
        title=_("Similar to %(name)s") % {"name": source.name},
        icon="images",
        params={"similar": str(source.pk)},
        matches=matches,
        empty_title=empty_title,
        empty_text=empty_text,
    )


def _description_ranking(request, scope, query):
    error = ""
    try:
        shown = library_files(request.user, scope, blurred=shown_blurred(request.user))
        matches = search_by_description(shown, query)
    except QueryEmbeddingUnavailable:
        matches = []
        error = _("The search could not run right now. Try again in a moment.")
    return _Ranking(
        title=_("“%(query)s”") % {"query": query},
        icon="search",
        params={"q": query},
        matches=matches,
        empty_title=_("No match"),
        empty_text=_(
            "No photo or video in this library matches this description. "
            "Describe what it shows: a place, an object, a scene."
        ),
        error=error,
    )


def _ranked_entries(similar, photos, matches):
    """The tiles of a ranking. A similarity ranking opens with the
    near-duplicates, under a heading of their own, so the shots of one
    moment show together."""
    if not similar:
        return [{"kind": "photo", "file": photo} for photo in photos]
    duplicates = {m.file_id for m in matches if m.near_duplicate}
    groups = (
        (_("Near-duplicates"), _("Almost the same shot."), True),
        (pgettext("photos ranking heading", "Similar"), "", False),
    )
    entries = []
    for title, note, near in groups:
        tiles = [p for p in photos if (p.pk in duplicates) == near]
        if tiles:
            entries.append({"kind": "heading", "title": title, "note": note})
            entries += [{"kind": "photo", "file": photo} for photo in tiles]
    return entries


def _ranked(request, query, similar):
    """The library ranked by likeness: ``?similar=`` the photos that look
    like one photo, near-duplicates first, ``?q=`` the photos a text
    describes. One page, no dates: past the first screens a match is no
    longer close.

    404 where the instance does not embed its photos, and on a photo the
    user cannot open.
    """
    if not embeddings_available():
        raise Http404
    defaults = _defaults(request.user)
    scope = _scope(request, defaults)
    if similar:
        ranking = _similar_ranking(request, scope, similar)
    else:
        ranking = _description_ranking(request, scope, query)
    matches = ranking.matches or []
    by_pk = {
        photo.pk: photo
        for photo in with_timeline_fields(
            library_files(
                request.user, scope, blurred=shown_blurred(request.user)
            ).filter(pk__in=[m.file_id for m in matches]),
            request.user,
        )
    }
    photos = []
    for match in matches:
        photo = by_pk.get(match.file_id)
        if photo is not None:
            # The moment of a video that matched: its tile shows it and
            # opens there.
            photo.match_at = match.timestamp
            if match.frame_id is not None:
                photo.match_frame_url = reverse(
                    "photos-video-frame", kwargs={"uuid": match.frame_id}
                )
            photos.append(photo)
    mark_tile_actions(photos, request.user)
    scope_params = _scope_params(scope, defaults)
    videos = sum(p.media_item.media_type == MediaItem.MediaType.VIDEO for p in photos)
    context = {
        "person_views": None,
        "active_view": "search",
        "ranking": ranking,
        "title": ranking.title,
        "title_icon": ranking.icon,
        "cluster": None,
        "count_label": _count_label(
            {"photos": len(photos) - videos, "videos": videos}, None
        ),
        "view_empty": not photos,
        "pending": 0,
        "date_param": "",
        "scope_tabs": _scope_tabs(request.user, scope, ranking.params, defaults),
        "type_tabs": [],
        "years": [],
        "tags": [
            {
                "tag": t,
                "url": _url_with(scope_params | {"tag": str(t.uuid)}),
                "active": False,
            }
            for t in library_tags(
                request.user, scope, blurred=shown_blurred(request.user)
            )
        ],
        "timeline_url": _url_with(scope_params),
        "recent_url": _url_with(scope_params | {"recent": "1"}),
        "favorites_url": _url_with(scope_params | {"favorites": "1"}),
        "search_scope": "" if not scope_params else scope_params["scope"],
        **_sidebar_albums(request.user),
        **_hidden_nav_context(request.user),
        **_faces_context(request.user),
        **_search_context(ranking.params.get("q", "")),
        **_display_context(request.user),
        "entries": _ranked_entries(bool(similar), photos, matches),
        "next_url": None,
    }
    return _render_page(request, "photos/ui/index.html", context)


@prefetchable
@login_required
@ensure_csrf_cookie
def index(request):
    """The timeline, opened at its newest photo or at ``?date=``.

    ``?person=`` narrows it to the photos of one person, ``?cluster=`` to
    those of one unnamed face cluster: a person's page is their timeline.
    ``?hidden=1`` shows what the user hid from the library instead, and
    nothing else does. ``?recent=1`` sorts it by upload date instead of
    capture date, ``?date=`` aside. ``?q=`` and ``?similar=`` rank the
    library by likeness instead (``_ranked``).
    """
    query = " ".join(request.GET.get("q", "").split())[:MAX_QUERY_LENGTH]
    similar = request.GET.get("similar", "")
    if query or similar:
        return _ranked(request, query, similar)
    who = _who(request)
    defaults = _defaults(request.user)
    hidden = who is None and is_truthy(request.GET.get("hidden"))
    recent = _recent(request, who, hidden)
    scope = _view_scope(request, defaults, who, hidden)
    favorites, media_type, tag = _filters(request, defaults)
    tz = get_user_timezone(request.user)
    date_param = "" if recent else request.GET.get("date", "")
    position = START
    if date_param:
        try:
            position = parse_date_position(date_param, tz)
        except ValueError:
            return HttpResponseBadRequest("Invalid date.")

    view_files = _filtered_library(request.user, scope, favorites, tag, who, hidden)
    files = _of_type(view_files, media_type)
    if recent:
        # Years are capture years: nothing to jump to in upload order.
        counts, year_rows = media_type_counts(view_files), []
    else:
        library = library_counts(view_files, tz)
        counts, year_rows = library.types(), library.years(media_type)
    scope_params = {} if hidden else _scope_params(scope, defaults)
    type_params = _type_params(media_type, defaults)
    view_filter_params = _view_filter_params(favorites, tag, who, hidden, recent)
    filter_params = view_filter_params | type_params
    view_params = scope_params | filter_params
    years = [
        {
            "label": str(year) if year is not None else _("Undated"),
            "count": count,
            "url": _url_with(
                view_params | {"date": str(year) if year is not None else UNDATED}
            ),
            "active": date_param == (str(year) if year is not None else UNDATED),
        }
        for year, count in year_rows
    ]

    if who is not None:
        active_view, icon = "people", "scan-face"
        title = who.person.display_name if who.person else _("Unnamed person")
    elif hidden:
        active_view, title, icon = (
            "hidden",
            pgettext("photos view", "Hidden"),
            "eye-off",
        )
    elif recent:
        active_view, title, icon = "recent", _("Recently added"), "clock"
    elif tag is not None:
        active_view, title, icon = f"tag:{tag.uuid}", tag.name, tag.icon or "tag"
    elif favorites:
        active_view, title, icon = "favorites", _("Favorites"), "star"
    else:
        active_view, title, icon = (
            "timeline",
            pgettext("photos library", "Timeline"),
            "images",
        )

    context = {
        "person_views": _person_views(request.user, who, "photos")
        if who is not None
        else None,
        "active_view": active_view,
        "is_timeline_view": active_view == "timeline",
        "is_recent_view": recent,
        "is_favorites_view": active_view == "favorites",
        "is_people_view": active_view == "people",
        "is_hidden_view": hidden,
        "media_type": media_type,
        "title": title,
        "title_icon": icon,
        "cluster": _who_card(who) if who is not None else None,
        "count_label": _count_label(counts, media_type),
        "view_empty": not (counts["photos"] or counts["videos"]),
        "pending": (
            unanalyzed_count(request.user, scope)
            if active_view in ("timeline", "recent") and media_type is None
            else 0
        ),
        "date_param": date_param,
        "latest_url": _url_with(view_params),
        "scope_tabs": (
            _scope_tabs(request.user, scope, filter_params, defaults)
            if who is None and not hidden
            else []
        ),
        "type_tabs": _type_tabs(
            counts, media_type, scope_params | view_filter_params, defaults
        ),
        "years": years,
        "tags": [
            {
                "tag": t,
                "url": _url_with(scope_params | {"tag": str(t.uuid)} | type_params),
                "active": tag is not None and t.pk == tag.pk,
            }
            for t in library_tags(
                request.user, scope, blurred=shown_blurred(request.user)
            )
        ],
        "timeline_url": _url_with(scope_params | type_params),
        "recent_url": _url_with(scope_params | {"recent": "1"} | type_params),
        "favorites_url": _url_with(scope_params | {"favorites": "1"} | type_params),
        "map_url": _url_with(scope_params | type_params, "photos_ui:map"),
        "search_scope": scope_params.get("scope", ""),
        **_sidebar_albums(request.user),
        **_hidden_nav_context(request.user, active=hidden),
        **_faces_context(request.user),
        **_search_context(),
        **_display_context(request.user),
        **_timeline_page_context(
            request,
            _paged(request.user, scope, files, favorites, tag, who, hidden, recent),
            position,
            tz,
            view_params,
            recent,
            who,
        ),
    }
    return _render_page(request, "photos/ui/index.html", context)


@login_required
def pending(request):
    """The timeline header's being-analyzed badge alone, polled after an import."""
    scope = _scope(request, _defaults(request.user))
    return render(
        request,
        "photos/ui/partials/pending_badge.html",
        {"pending": unanalyzed_count(request.user, scope)},
    )


@login_required
def timeline(request):
    """The page after ``?cursor=``, appended to the grid by alpine-ajax, or
    with ``?newer=`` the page above that photo, put on top of it. With
    ``?first=&last=``, the span between those two photos, put back where the
    grid had let it go (``_Span``)."""
    who = _who(request)
    defaults = _defaults(request.user)
    hidden = who is None and is_truthy(request.GET.get("hidden"))
    recent = _recent(request, who, hidden)
    scope = _view_scope(request, defaults, who, hidden)
    favorites, media_type, tag = _filters(request, defaults)
    span = _span(request)
    # Recently added opens on no date, so it has nothing above its first page.
    newer = span is None and not recent and "newer" in request.GET
    parse = parse_recent_cursor if recent else parse_cursor
    position, ends = START, None
    try:
        if span is None:
            position = parse(request.GET.get("newer" if newer else "cursor", ""))
        else:
            ends = span.decoded(parse)
    except ValueError:
        return HttpResponseBadRequest("Invalid cursor.")
    files = _of_type(
        _filtered_library(request.user, scope, favorites, tag, who, hidden),
        media_type,
    )
    context = _timeline_page_context(
        request,
        _paged(request.user, scope, files, favorites, tag, who, hidden, recent),
        position,
        get_user_timezone(request.user),
        ({} if hidden else _scope_params(scope, defaults))
        | _view_filter_params(favorites, tag, who, hidden, recent)
        | _type_params(media_type, defaults),
        recent,
        who,
        newer,
        ends,
    )
    return render(request, _page_template(newer, span), context)


def _page_template(newer=False, span=None):
    """The partial a part of a listing is answered with: a page for the
    foot of the grid, one for its head, or a span for where it was."""
    if span is not None:
        name = "timeline_span"
    else:
        name = "timeline_newer_page" if newer else "timeline_page"
    return f"photos/ui/partials/{name}.html"


# Leaflet's deepest zoom on the usual tile servers: street level and a bit.
MAP_MAX_ZOOM = 19


def _map_view(request):
    """The center and zoom ``?lat=&lng=&z=`` open the Map page on, or None
    for none or a malformed one: the page then fits the whole library."""
    try:
        latitude = float(request.GET["lat"])
        longitude = float(request.GET["lng"])
        zoom = float(request.GET["z"])
    except KeyError, ValueError:
        return None
    if not (
        -90 <= latitude <= 90 and -180 <= longitude <= 180 and 0 <= zoom <= MAP_MAX_ZOOM
    ):
        return None
    return {"lat": latitude, "lng": longitude, "zoom": zoom}


def _map_period(request):
    """The months ``?from=&to=`` (``YYYY-MM``, both included) narrow the Map
    page to, as month indexes (services/library_map.py), or None for none.

    ValueError on a malformed month, a missing end, or one before the start.
    """
    raw_from = request.GET.get("from", "")
    raw_to = request.GET.get("to", "")
    if not raw_from and not raw_to:
        return None
    first, last = parse_month(raw_from), parse_month(raw_to)
    if first > last:
        raise ValueError("A period ends after it starts.")
    return first, last


def _map_query(scope, media_type, period=None):
    """The parameters naming what the map shows, spelled out whatever the
    defaults: the page hands them to its points and grid requests."""
    query = {
        "scope": _scope_token(scope),
        "type": media_type.value if media_type is not None else ALL_TYPES,
    }
    if period is not None:
        query |= {"from": month_token(period[0]), "to": month_token(period[1])}
    return query


def _points_query(scope, media_type, blurred=None):
    """What ``_map_query`` names, as the media API takes it: a group is a
    filter of its own there, no type is both kinds, and what the Hide preference
    leaves out is ``blurred=false``."""
    query = {"scope": scope} if isinstance(scope, str) else {"group": scope.pk}
    if media_type is not None:
        query["type"] = media_type.value
    if blurred is False:
        query["blurred"] = "false"
    return query


@login_required
@ensure_csrf_cookie
def library_map(request):
    """The Map page: the located photos of the library on a map, grouped
    while they crowd, and beside it the grid of those in the area on screen.

    ``?lat=&lng=&z=`` open it on a view, ``?from=&to=`` on a period; the
    page keeps both in its URL as they change. Malformed ones are dropped:
    they only say where the map was left. The map waits for the user to
    turn the ``show_map`` setting on, as the photo's own does.
    """
    if not map_available():
        raise Http404
    defaults = _defaults(request.user)
    scope = _scope(request, defaults)
    media_type = _media_type(request, defaults)
    try:
        period = _map_period(request)
    except ValueError:
        period = None
    blurred = shown_blurred(request.user)
    counts = media_type_counts(
        located(library_files(request.user, scope, blurred=blurred))
    )
    scope_params = _scope_params(scope, defaults)
    type_params = _type_params(media_type, defaults)
    query = urlencode(_map_query(scope, media_type))
    enabled = show_map(request.user)
    context = {
        "active_view": "map",
        "is_map_view": True,
        "title": _("Map"),
        "count_label": _count_label(counts, media_type),
        "view_empty": not (counts["photos"] or counts["videos"]),
        "map_offer_server": tile_server(),
        "map_config": {
            "tileUrl": settings.PHOTOS_MAP_TILE_URL,
            "tileUrlDark": settings.PHOTOS_MAP_TILE_URL_DARK,
            "attribution": settings.PHOTOS_MAP_TILE_ATTRIBUTION,
            "maxZoom": MAP_MAX_ZOOM,
            "pointsUrl": (
                f"{reverse('photos-media-map')}"
                f"?{urlencode(_points_query(scope, media_type, blurred))}"
            ),
            "photosUrl": f"{reverse('photos_ui:map_photos')}?{query}",
            "view": _map_view(request),
            "period": (
                {"from": month_token(period[0]), "to": month_token(period[1])}
                if period is not None
                else None
            ),
        }
        if enabled
        else None,
        "scope_tabs": _scope_tabs(
            request.user, scope, type_params, defaults, "photos_ui:map"
        ),
        "type_tabs": _type_tabs(
            counts, media_type, scope_params, defaults, "photos_ui:map"
        ),
        "tags": [
            {
                "tag": t,
                "url": _url_with(scope_params | {"tag": str(t.uuid)} | type_params),
                "active": False,
            }
            for t in library_tags(
                request.user, scope, blurred=shown_blurred(request.user)
            )
        ],
        "timeline_url": _url_with(scope_params | type_params),
        "recent_url": _url_with(scope_params | {"recent": "1"} | type_params),
        "favorites_url": _url_with(scope_params | {"favorites": "1"} | type_params),
        "map_url": _url_with(scope_params | type_params, "photos_ui:map"),
        **_sidebar_albums(request.user),
        **_hidden_nav_context(request.user),
        **_faces_context(request.user),
        **_display_context(request.user),
    }
    return _render_page(request, "photos/ui/map.html", context)


@login_required
def library_map_photos(request):
    """The grid beside the map: the photos of the area ``?bbox=``
    (west,south,east,north) newest first, within ``?from=&to=`` when set.

    The first page comes in its panel, with how many photos the area holds;
    ``?cursor=`` asks for the page after it, appended by alpine-ajax as the
    timeline's are, and ``?first=&last=`` for a span the grid had let go.
    400 on a malformed area, period or cursor.
    """
    if not map_available():
        raise Http404
    defaults = _defaults(request.user)
    scope = _scope(request, defaults)
    media_type = _media_type(request, defaults)
    raw_cursor = request.GET.get("cursor", "")
    span = _span(request)
    tz = get_user_timezone(request.user)
    try:
        area = parse_area(request.GET.get("bbox", ""))
        period = _map_period(request)
        position = parse_cursor(raw_cursor) if raw_cursor else START
        ends = span.decoded(parse_cursor) if span is not None else None
    except ValueError:
        return HttpResponseBadRequest("Invalid area, period or cursor.")
    files = in_area(
        _of_type(
            library_files(request.user, scope, blurred=shown_blurred(request.user)),
            media_type,
        ),
        area,
    )
    if period is not None:
        files = in_period(files, *period, tz)
    view_params = _map_query(scope, media_type, period) | {
        "bbox": f"{area.west},{area.south},{area.east},{area.north}"
    }
    tiles = partial(with_timeline_fields, user=request.user)
    if ends is not None:
        page = _dated_span(files, ends, tz, tiles)
    else:
        page = timeline_page(files, position, tz, tiles)
    context = _page_context(request, page, reverse("photos_ui:map_photos"), view_params)
    if raw_cursor or span is not None:
        return render(request, _page_template(span=span), context)
    context["count_label"] = _count_label(media_type_counts(files), media_type)
    return render(request, "photos/ui/partials/map_photos.html", context)


# Members a shared album's header shows by their avatar; the rest are a count.
HEADER_MEMBERS = 5


def _album_sharing(album, role):
    """Who an album page says the album is shared with, or None for an
    album nobody else can open: its members' first avatars and their
    count, and who shared it when the viewer was invited."""
    if album.group_id is None and not album.shares.exists():
        return None
    members = album_members(album).order_by("username")
    return {
        "members": list(members[:HEADER_MEMBERS]),
        "count": members.count(),
        "shared_by": album.owner if role != OWNER and album.group_id is None else None,
        "role_label": None if role == OWNER else AlbumShare.Role(role).label,
    }


@login_required
@ensure_csrf_cookie
def album(request, uuid):
    """An album, as the timeline shows it: by capture date or in its own order.

    Opening it reads the notifications about it: the invitation and the
    photos added since.
    """
    album = reachable_album(request.user, uuid)
    if album is None:
        raise Http404
    role = get_album_role(request.user, album)
    mark_source_read(request.user, album)
    tz = get_user_timezone(request.user)
    blurred = shown_blurred(request.user)
    files = album_files(request.user, album, blurred=blurred)
    card = album_cards(request.user, [album], blurred=blurred)[0]
    first, last = album_date_range(files)
    library_url = _url_with({})
    context = {
        "active_view": f"album:{album.uuid}",
        "title": album.title,
        "title_icon": "book-image",
        "count_label": _count_label(media_type_counts(files), None),
        "album": {
            "card": card,
            "manual": album.sort_mode == Album.SortMode.MANUAL,
            "date_range": _date_range_label(first, last, tz),
            "sharing": _album_sharing(album, role),
        },
        "album_data": {
            "uuid": str(album.uuid),
            "title": album.title,
            "description": album.description,
            "sort_mode": album.sort_mode,
        },
        "tags": [
            {"tag": t, "url": _url_with({"tag": str(t.uuid)}), "active": False}
            for t in library_tags(
                request.user, MINE, blurred=shown_blurred(request.user)
            )
        ],
        "timeline_url": library_url,
        "recent_url": _url_with({"recent": "1"}),
        "favorites_url": _url_with({"favorites": "1"}),
        **_sidebar_albums(request.user, album),
        **_hidden_nav_context(request.user),
        **_faces_context(request.user),
        **_display_context(request.user),
        **_album_page_context(request, album, role, files, None, tz),
    }
    return _render_page(request, "photos/ui/index.html", context)


@login_required
def album_timeline(request, uuid):
    """The page of an album after ``?cursor=``, appended by alpine-ajax, or
    with ``?first=&last=`` a span of it the grid had let go, in an album
    sorted by date."""
    album = reachable_album(request.user, uuid)
    if album is None:
        raise Http404
    span = _span(request)
    try:
        context = _album_page_context(
            request,
            album,
            get_album_role(request.user, album),
            album_files(request.user, album, blurred=shown_blurred(request.user)),
            request.GET.get("cursor", ""),
            get_user_timezone(request.user),
            span,
        )
    except ValueError:
        return HttpResponseBadRequest("Invalid cursor.")
    return render(request, _page_template(span=span), context)


def _viewer_html(request, file_obj, content_url, blur):
    """*file_obj* in the Files viewer that fits it, read-only, its bytes
    fetched from *content_url*, covered when sensitive under the *blur*
    preference; empty when no viewer fits it."""
    if not file_obj.is_viewable():
        return ""
    viewer_class = get_viewer_by_slug(file_obj.viewer) or ViewerRegistry.get_viewer(
        file_obj.type, file_obj.name
    )
    if viewer_class is None:
        return ""
    viewer = viewer_class(file_obj)
    viewer._user_can_edit = False
    viewer._content_url = content_url
    return veil_sensitive(viewer.render(request), sensitive_level(file_obj), blur)


@login_required
def album_viewer(request, uuid, file_uuid):
    """The Files viewer panel for a photo of an album the viewer cannot open
    in Files: read-only, its bytes served through the album."""
    album = reachable_album(request.user, uuid)
    if album is None:
        raise Http404
    file_obj = album_files(request.user, album).filter(uuid=file_uuid).first()
    if file_obj is None:
        raise Http404
    html = _viewer_html(
        request,
        file_obj,
        reverse("photo-album-item-content", args=[album.uuid, file_obj.uuid]),
        blur_preference(request.user),
    )
    if not html:
        return HttpResponse(
            render_viewer_panel(
                '<div class="p-8 text-center text-error">No preview for this file</div>',
                request,
            ),
            status=400,
        )
    return HttpResponse(render_viewer_panel(html, request))


def _link_url(name, link, *args, **params):
    """The URL *name* for *link*."""
    url = reverse(name, args=[link.token, *args])
    return f"{url}?{urlencode(params)}" if params else url


def _shared_tiles(link, photos):
    """Point each photo of a linked album's page at its thumbnail and at the
    page that shows it, both through the link."""
    for photo in photos:
        photo.shared_thumbnail_url = versioned_thumbnail_url(
            _link_url("photo-album-link-thumbnail", link, photo.uuid),
            photo,
        )
        photo.shared_view_url = _link_url(
            "photos_ui:shared_album", link, photo=photo.uuid
        )


def _album_tz(album):
    """The time zone a linked album's days are cut in: its owner's, since a
    visitor has none."""
    return get_user_timezone(album.owner)


def _link_tiles(files):
    """What a tile of a linked album shows: the visitor has no favorites,
    and no folder of the owner's to browse."""
    return files.select_related("media_item", "media_info")


def _shared_page_context(link, cursor):
    """The page of the linked album after *cursor* (the first for None).

    ValueError on a malformed cursor.
    """
    album = link.album
    page = _album_page(album, link_files(album), _link_tiles, cursor, _album_tz(album))
    _shared_tiles(link, page.photos)
    page_url = reverse("photos_ui:shared_album_timeline", args=[link.token])
    return _paging(page, page_url, {}) | {
        "tile_template": "photos/ui/partials/shared_tile.html",
    }


def _shared_neighbours(link, files, file_obj):
    """Where the photos around *file_obj* are, in the album's order, as
    ``(previous_url, next_url, position, total)``; the URLs are empty at
    either end."""
    album = link.album
    if album.sort_mode == Album.SortMode.MANUAL:
        ordered = with_album_fields(files, album).order_by("album_position", "uuid")
    else:
        ordered = files.order_by(
            F("media_item__taken_at").desc(nulls_last=True), "-created_at", "-uuid"
        )
    uuids = list(ordered.values_list("uuid", flat=True))
    index = uuids.index(file_obj.uuid)

    def url(i):
        if 0 <= i < len(uuids):
            return _link_url("photos_ui:shared_album", link, photo=uuids[i])
        return ""

    return url(index - 1), url(index + 1), index + 1, len(uuids)


def _shared_photo_context(request, link, files, file_obj):
    previous_url, next_url, position, total = _shared_neighbours(link, files, file_obj)
    download_url = ""
    if link.allow_download:
        download_url = _link_url("photo-album-link-download", link, file_obj.uuid)
    content_url = _link_url("photo-album-link-content", link, file_obj.uuid)
    return {
        "file": file_obj,
        # Blurred as by default, whoever is signed in: the shared page blurs
        # its tiles the same way (files/ui/shared_base.html).
        "viewer_html": _viewer_html(request, file_obj, content_url, DEFAULT_BLUR),
        "download_url": download_url,
        "previous_url": previous_url,
        "next_url": next_url,
        "position": position,
        "total": total,
    }


@ensure_csrf_cookie
def shared_album(request, token):
    """The page a public album link opens, without an account.

    The grid of the album, or with ``?photo=`` one of its photos in the
    viewer, between the ones before and after it. Going from one to the
    other swaps ``#shared-album-content`` alone.
    """
    link = find_link(token)
    if link is None:
        raise Http404
    if link.is_expired:
        return render(request, "photos/ui/shared_album.html", {"expired": True})
    if not has_access(link, request):
        return render(
            request,
            "photos/ui/shared_album.html",
            {
                "needs_password": True,
                "share_token": token,
                "verify_url": reverse("photo-album-link-verify", args=[token]),
                "page_url": reverse("photos_ui:shared_album", args=[token]),
            },
        )

    album = link.album
    files = link_files(album)
    first, last = album_date_range(files)
    context = {
        "album": album,
        "count_label": _count_label(media_type_counts(files), None),
        "date_range": _date_range_label(first, last, _album_tz(album)),
        "album_url": _link_url("photos_ui:shared_album", link),
        "archive_url": (
            _link_url("photo-album-link-archive", link) if link.allow_download else ""
        ),
    }
    if request.GET.get("photo"):
        photo_uuid = parse_uuid_or_none(request.GET["photo"])
        file_obj = None
        if photo_uuid is not None:
            file_obj = (
                files.select_related("media_item").filter(uuid=photo_uuid).first()
            )
        if file_obj is None:
            raise Http404
        context["photo"] = _shared_photo_context(request, link, files, file_obj)
    else:
        context.update(_shared_page_context(link, None))

    if request.headers.get("X-Alpine-Request"):
        response = render(
            request, "photos/ui/shared_album.html#shared-album-content", context
        )
        patch_cache_control(response, private=True, no_store=True)
        return response
    record_view(link)
    response = render(request, "photos/ui/shared_album.html", context)
    if link.has_password:
        # What the page shows depends on the visitor's access cookie.
        patch_cache_control(response, private=True, no_store=True)
    return response


def shared_album_timeline(request, token):
    """The page of a linked album after ``?cursor=``, appended as the
    visitor scrolls."""
    link = find_link(token)
    if link is None or link.is_expired:
        raise Http404
    if not has_access(link, request):
        raise Http404
    try:
        context = _shared_page_context(link, request.GET.get("cursor", ""))
    except ValueError:
        return HttpResponseBadRequest("Invalid cursor.")
    return render(request, "photos/ui/partials/timeline_page.html", context)


def _people_clusters(user):
    """The user's clusters holding a live photo, largest first, each counting
    in ``photo_count`` the photos the Hide preference leaves shown.

    A cluster seen only in what Hide leaves out stays in the list: a person's
    card renames and merges every cluster it holds, and one left out of it
    would keep the old name. Their cards drop it by its count once grouped.
    """
    clusters = list(
        user_face_clusters(user)
        .filter(photo_count__gt=0)
        .select_related("person")
        .order_by("-photo_count", "-face_count", "created_at")
    )
    blurred = shown_blurred(user)
    if blurred is None:
        return clusters
    shown = dict(
        user_face_clusters(user, blurred=blurred)
        .filter(pk__in=[c.pk for c in clusters])
        .values_list("pk", "photo_count")
    )
    for cluster in clusters:
        cluster.photo_count = shown.get(cluster.pk, 0)
    clusters.sort(key=lambda c: (-c.photo_count, -c.face_count, c.created_at))
    return clusters


@login_required
@ensure_csrf_cookie
def people(request):
    """The People tab: the user's face clusters, or the way to turn them on."""
    if not faces_available():
        raise Http404
    show_hidden = is_truthy(request.GET.get("hidden"))
    enabled = faces_enabled(request.user)
    clusters = _people_clusters(request.user)
    persons = [card for card in person_cards(clusters) if card.photo_count]
    loose = [c for c in clusters if cluster_person(c) is None and c.photo_count]
    named = [_person_card(card) for card in persons if card.hidden == show_hidden]
    unnamed = [_cluster_card(c) for c in loose if c.hidden == show_hidden]
    hidden = hidden_faces(request.user)
    has_hidden = (
        any(card.hidden for card in persons)
        or any(c.hidden for c in loose)
        or hidden.total > 0
    )
    progress = face_progress(request.user) if enabled else None
    context = {
        **_people_shell_context(request.user),
        "named": named,
        "unnamed": unnamed,
        "people_count": len(named) + len(unnamed),
        "unnamed_count": sum(not c.hidden for c in loose),
        "show_hidden": show_hidden,
        "hidden_faces": (
            {"faces": _face_items(hidden.face_ids), "total": hidden.total}
            if show_hidden
            else None
        ),
        "has_hidden": enabled and has_hidden,
        "people_hidden_url": f"{reverse('photos_ui:people')}?hidden=1",
        "progress": progress,
        "analyzing": progress is not None and progress["analyzed"] < progress["total"],
    }
    return _render_page(request, "photos/ui/people.html", context)


def _people_shell_context(user):
    """The sidebar and shell of a page under the People tab."""
    return {
        "active_view": "people",
        "is_people_view": True,
        "title": _("People"),
        "tags": [
            {"tag": t, "url": _url_with({"tag": str(t.uuid)}), "active": False}
            for t in library_tags(user, MINE, blurred=shown_blurred(user))
        ],
        "timeline_url": _url_with({}),
        "recent_url": _url_with({"recent": "1"}),
        "favorites_url": _url_with({"favorites": "1"}),
        **_sidebar_albums(user),
        "review_url": reverse("photos_ui:people_review"),
        **_hidden_nav_context(user),
        **_faces_context(user),
        **_display_context(user),
    }


def _person_summary(card):
    return {
        "uuid": str(card.person.pk),
        "name": card.person.display_name,
        "cover_url": _crop_url(card.cover_cluster.cover_id),
        "photo_count": card.photo_count,
    }


def _face_items(face_ids):
    """What a board shows of each of *face_ids*, in that order: the crop, and
    the photo or the moment of the video it was found in, for the tile to
    open it, and the cluster it is in, for its menu to make it the cover."""
    rows = {
        row[0]: row
        for row in Face.objects.filter(pk__in=face_ids).values_list(
            "pk",
            "file_id",
            "file__name",
            "file__type",
            "assignment",
            "timestamp",
            "cluster_id",
        )
    }
    return [
        {
            "uuid": str(pk),
            "crop_url": _crop_url(pk),
            "file": str(rows[pk][1]),
            "file_name": rows[pk][2],
            "file_type": rows[pk][3],
            "assignment": rows[pk][4],
            "timestamp": rows[pk][5],
            "cluster": str(rows[pk][6]) if rows[pk][6] else None,
        }
        for pk in face_ids
        if pk in rows
    ]


# Cards the review page holds at once; the next ones come after a reload.
REVIEW_CARDS = 30
# What one item of a card is worth, by kind. Faces come first: a name given
# to a face is what the people found by their body are then suggested from,
# and their cards ask about many more items each - a folder of silhouettes
# would otherwise bury every face.
_REVIEW_KIND_WEIGHT = {
    "check": 1.0,
    "cluster": 1.0,
    "loose": 1.0,
    "outfit": 0.25,
    "silhouette": 0.05,
}
# Among cards of the same weight, the named people's doubts first.
_REVIEW_ORDER = {"check": 0, "cluster": 1, "loose": 2, "outfit": 3, "silhouette": 4}


def _appearance_items(appearance_ids):
    """What a review card shows of each of *appearance_ids*, in that order:
    the torso, and the photo it was found in, for the tile to open it."""
    rows = {
        row[0]: row
        for row in Appearance.objects.filter(pk__in=appearance_ids).values_list(
            "pk", "file_id", "file__name", "file__type"
        )
    }
    return [
        {
            "uuid": str(pk),
            "crop_url": reverse("photos-appearance-crop", kwargs={"uuid": pk}),
            "file": str(rows[pk][1]),
            "file_name": rows[pk][2],
            "file_type": rows[pk][3],
            "timestamp": None,
        }
        for pk in appearance_ids
        if pk in rows
    ]


def _review_cards(user):
    """What the review page asks about, one card at a time: a group of faces
    and who they may be. The unnamed clusters, the faces the grouping put
    under a named person without being sure, and the look-alike groups of
    faces in no cluster, and the people found by their body - the cards
    settling the most photos first, a face counting for more than a body."""
    reads = ReviewReads(user)
    cards = [
        {
            "kind": "cluster",
            "key": f"cluster-{item.cluster.pk}",
            "cluster": str(item.cluster.pk),
            "guess": _person_summary(item.suggestion) if item.suggestion else None,
            "cover_url": _crop_url(item.cluster.cover_id),
            "url": _url_with({"cluster": str(item.cluster.pk)}),
            "photo_count": item.cluster.photo_count,
            "total": item.cluster.face_count,
            "face_ids": item.face_ids,
            "weight": item.cluster.photo_count,
        }
        for item in unnamed_queue(user, limit=REVIEW_CARDS, reads=reads)
    ]
    for doubts in doubtful_faces(user, reads):
        person = _person_summary(doubts.card)
        cards.append(
            {
                "kind": "check",
                "key": f"check-{person['uuid']}",
                "cluster": None,
                "guess": person,
                "cover_url": person["cover_url"],
                "url": _url_with({"person": person["uuid"]}),
                "photo_count": person["photo_count"],
                "total": doubts.total,
                "face_ids": tuple(face.face_id for face in doubts.faces),
                "weight": doubts.total,
            }
        )
    for outfits in outfit_suggestions(user, reads):
        person = _person_summary(outfits.card)
        cards.append(
            {
                "kind": "outfit",
                "key": f"outfit-{person['uuid']}",
                "cluster": None,
                "guess": person,
                "cover_url": person["cover_url"],
                "url": _url_with({"person": person["uuid"]}),
                "photo_count": person["photo_count"],
                "total": outfits.total,
                "appearance_ids": outfits.appearance_ids,
                "weight": outfits.total,
            }
        )
    for group in unassigned_groups(user, reads):
        cards.append(
            {
                "kind": "loose",
                "key": f"loose-{group.face_ids[0]}",
                "cluster": None,
                "guess": _person_summary(group.suggestion)
                if group.suggestion
                else None,
                "cover_url": _crop_url(group.face_ids[0]),
                "url": None,
                "photo_count": None,
                "total": len(group.face_ids),
                "face_ids": group.face_ids,
                "weight": len(group.face_ids),
            }
        )
    for group in silhouette_groups(user, reads):
        guess = _person_summary(group.guess) if group.guess else None
        cards.append(
            {
                "kind": "silhouette",
                "key": f"silhouette-{group.appearance_ids[0]}",
                "cluster": None,
                "guess": guess,
                "cover_url": guess["cover_url"]
                if guess
                else reverse(
                    "photos-appearance-crop", kwargs={"uuid": group.appearance_ids[0]}
                ),
                "url": _url_with({"person": guess["uuid"]}) if guess else None,
                "photo_count": guess["photo_count"] if guess else None,
                "folder": group.folder_name,
                "alone": group.alone,
                "total": group.total,
                "appearance_ids": group.appearance_ids,
                "weight": group.total,
            }
        )
    cards.sort(
        key=lambda card: (
            -card["weight"] * _REVIEW_KIND_WEIGHT[card["kind"]],
            _REVIEW_ORDER[card["kind"]],
        )
    )
    # The unnamed clusters past the first page were not read: they are
    # counted, the doubts and loose groups all are cards already.
    to_name = unnamed_count(user)
    to_check = sum(card["kind"] != "cluster" for card in cards)
    cards = cards[:REVIEW_CARDS]
    faces = {
        UUID(item["uuid"]): item
        for item in _face_items(
            [pk for card in cards for pk in card.get("face_ids", ())]
        )
    }
    faces |= {
        UUID(item["uuid"]): item
        for item in _appearance_items(
            [pk for card in cards for pk in card.get("appearance_ids", ())]
        )
    }
    for card in cards:
        # The tiles of an outfit or a silhouette card are people found by
        # their body: the page lays them out as it does faces.
        ids = card.pop("face_ids", None) or card.pop("appearance_ids", ())
        del card["weight"]
        card["faces"] = [faces[pk] for pk in ids if pk in faces]
    return {"cards": cards, "to_name": to_name, "to_check": to_check}


def _review_left_label(to_name, to_check):
    """The review page's header count; leftLabel() in faces.js keeps it."""
    parts = []
    if to_name:
        parts.append(
            ngettext("%(count)s person to name", "%(count)s people to name", to_name)
            % {"count": to_name}
        )
    if to_check:
        parts.append(
            ngettext("%(count)s to check", "%(count)s to check", to_check)
            % {"count": to_check}
        )
    return " · ".join(parts)


@login_required
@ensure_csrf_cookie
def people_review(request):
    """Naming people and checking faces one card after the other."""
    if not faces_available():
        raise Http404
    if not faces_enabled(request.user):
        # The opt-in card lives on the People tab.
        return redirect("photos_ui:people")
    review = _review_cards(request.user)
    context = {
        **_people_shell_context(request.user),
        "review": review,
        "review_left_label": _review_left_label(review["to_name"], review["to_check"]),
    }
    return _render_page(request, "photos/ui/people_review.html", context)


def _person_views(user, who, active):
    """The tabs of a person's page: their photos, their faces, and the
    people found by their body said to be them while there are any."""
    query = urlencode(who.params)
    views = [
        {
            "label": _("Photos"),
            "icon": "images",
            "url": _url_with(who.params),
            "active": active == "photos",
        },
        {
            "label": _("Faces"),
            "icon": "scan-face",
            "url": f"{reverse('photos_ui:person_faces')}?{query}",
            "active": active == "faces",
        },
    ]
    if who.person is not None and (
        active == "silhouettes" or confirmed_appearance_files(user, who.person).exists()
    ):
        views.append(
            {
                "label": _("Silhouettes"),
                "icon": "person-standing",
                "url": f"{reverse('photos_ui:person_silhouettes')}?{query}",
                "active": active == "silhouettes",
            }
        )
    return views


@login_required
@ensure_csrf_cookie
def person_faces_view(request):
    """A person's faces rather than their photos, to pick the ones that are
    someone else. Same ``?person=`` or ``?cluster=`` as their timeline;
    ``?show=check`` or ``?show=confirmed`` narrows the faces."""
    if not faces_available():
        raise Http404
    if not faces_enabled(request.user):
        return redirect("photos_ui:people")
    who = _who(request)
    if who is None:
        raise Http404
    show = request.GET.get("show")
    if show not in (ALL_FACES, TO_CHECK, CONFIRMED):
        show = ALL_FACES
    page = person_faces(request.user, who.clusters, show)
    base = f"{reverse('photos_ui:person_faces')}?{urlencode(who.params)}"
    context = {
        **_people_shell_context(request.user),
        "title": who.person.display_name if who.person else _("Unnamed person"),
        "cluster": _who_card(who),
        "person_views": _person_views(request.user, who, "faces"),
        "board": {"faces": _face_items(page.face_ids), "total": page.total},
        "count": page.total,
        "shows": [
            {
                "label": label,
                "url": base if value == ALL_FACES else f"{base}&show={value}",
                "active": value == show,
            }
            for value, label in (
                (ALL_FACES, pgettext("faces", "All")),
                (TO_CHECK, pgettext("faces", "Not confirmed")),
                (CONFIRMED, pgettext("faces", "Confirmed")),
            )
        ],
    }
    return _render_page(request, "photos/ui/person_faces.html", context)


@login_required
@ensure_csrf_cookie
def person_silhouettes_view(request):
    """The people found by their body the user said are a person, to take
    out the ones that are someone else. Same ``?person=`` as their
    timeline; a cluster named after nobody has none."""
    if not faces_available():
        raise Http404
    if not faces_enabled(request.user):
        return redirect("photos_ui:people")
    who = _who(request)
    if who is None or who.person is None:
        raise Http404
    page = person_silhouettes(request.user, who.person)
    context = {
        **_people_shell_context(request.user),
        "title": who.person.display_name,
        "cluster": _who_card(who),
        "person_views": _person_views(request.user, who, "silhouettes"),
        "board": {
            "faces": _appearance_items(page.appearance_ids),
            "total": page.total,
        },
        "count": page.total,
        "person": {"uuid": str(who.person.pk), "name": who.person.display_name},
    }
    return _render_page(request, "photos/ui/person_silhouettes.html", context)
