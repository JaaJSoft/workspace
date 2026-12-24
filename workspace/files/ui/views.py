import json
import logging
from dataclasses import dataclass
from urllib.parse import quote, urlencode

from csp.decorators import csp
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Case, Count, Exists, OuterRef, Q, Value, When
from django.db.models.functions import Lower
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from workspace.common.charts import donut_chart
from workspace.common.logging import scrub
from workspace.common.prefetch import prefetchable
from workspace.common.uuids import parse_uuid_or_none
from workspace.files.actions import ActionRegistry
from workspace.files.filters import SentShareFilter, ShareLinkFilter
from workspace.files.properties_sections import render_properties_sections
from workspace.files.queries import (
    FilePermission,
    can_access,
    get_permission,
    owned_share_links,
    reads_full_path,
    sent_shares,
    trash_permission,
    user_group_files_qs,
    visible_ancestors,
    visible_path,
)
from workspace.files.sensitivity import (
    DEFAULT_BLUR,
    blur_preference,
    sensitive_level,
    with_sensitivity,
)
from workspace.files.services import listing as listing_service
from workspace.files.services.filetype import (
    format_name,
    get_color,
    get_icon,
    get_viewer_by_slug,
)
from workspace.files.services.listing import (
    PAGE_SIZE,
    InvalidListing,
    Listing,
    ListingView,
)
from workspace.files.services.pins import visible_pins
from workspace.files.services.public_links import (
    access_token_opens,
    presented_access_token,
    resolve_within,
)
from workspace.files.services.readme import (
    README_MAX_BYTES,
    find_readme,
    readme_version,
)
from workspace.files.services.scanning.policy import with_scan
from workspace.files.services.shortcuts import (
    ShortcutState,
    attach_resolutions,
    opens_as,
)
from workspace.files.services.storage_analysis import (
    CATEGORY_META,
    QUERY_MAX_LENGTH,
    analyze_storage,
)
from workspace.files.services.storage_gauge import StorageGauge, personal_gauge
from workspace.files.services.tags import viewer_file_tags
from workspace.files.services.thumbnails.versions import versioned_thumbnail_url
from workspace.files.user_settings import VIEW_MODES
from workspace.files.views.share_links import _record_access
from workspace.files.webdav import namespace as webdav_namespace
from workspace.users.services.settings import get_module_settings

from ..models import (
    File,
    FileFavorite,
    FileShare,
    FileShareLink,
    PinnedFolder,
    Tag,
    tree_q,
)
from .viewers import (
    CARD_PREVIEW_TEMPLATE,
    MarkdownViewer,
    ViewerRegistry,
    preview_context,
    preview_targets,
    previews_response,
    render_file_preview,
    render_preview_placeholder,
    render_viewer_panel,
    veil_sensitive,
)

logger = logging.getLogger(__name__)

RECENT_FILES_LIMIT = settings.RECENT_FILES_LIMIT
INITIAL_EVENTS_LIMIT = 15
# How many rows each list of "Shared by me" opens with and grows by.
SENT_PAGE_SIZE = 25
MAX_EVENTS_LIMIT = 200
# A public share link has no authentication behind it, so an unbounded
# listing would let anyone turn one link into a folder-dump DoS.
SHARED_FOLDER_PAGE_SIZE = 200
# The orders the public listing offers, folders first in each; the last
# field makes the order total, so a page never repeats or skips a row.
SHARED_ORDERINGS = {
    "name": (Lower("name"), "pk"),
    "-name": (Lower("name").desc(), "-pk"),
    "modified": ("updated_at", "pk"),
    "-modified": ("-updated_at", "-pk"),
    "size": ("size", Lower("name"), "pk"),
    "-size": ("-size", Lower("name"), "pk"),
}
SHARED_DEFAULT_ORDERING = "name"
SHARED_SEARCH_MAX_LENGTH = 100
# The kinds of file (File.category) a public folder opens in the grid for,
# when most of its files are of them.
SHARED_GRID_CATEGORIES = ("image", "video")
# How many nodes one ?nodes= request of a listing may name. Past it the whole
# listing is re-rendered instead, and the list has to fit in a request line.
LISTING_NODES_LIMIT = 50
# What a request adds to a listing's URL to read a part of it, never part
# of the listing it names: a page (after), the rows a re-render keeps
# (until), a few nodes (nodes), the file the viewer shows (open).
LISTING_REQUEST_PARAMS = ("after", "until", "nodes", "open")
# The listings a flag of the query string names, the user's root otherwise.
LISTING_VIEWS = ("shared", "favorites", "recent")


def present_shortcuts(user, nodes):
    """Resolve the shortcuts among *nodes* once, for their rows to render.

    Each shortcut gets ``shortcut_state``; ``resolved_target``, the target or
    None when the viewer may not know it; ``shortcut_target_path``, the
    target's path as that viewer may read it; ``shortcut_title``, the line
    its row shows on hover; and ``shortcut_opens``, what clicking it does (an
    ``Opens`` value, empty when nothing). Rows must read these, never
    ``shortcut_target``, which would load the target for every row and hand
    the template a node its viewer may have no access to.
    """
    shortcuts = [node for node in nodes if node.node_type == File.NodeType.SHORTCUT]
    attach_resolutions(user, shortcuts)
    for node in shortcuts:
        resolution = node.shortcut_resolution
        target = resolution.target
        node.shortcut_state = resolution.state
        node.resolved_target = target
        node.shortcut_target_path = (
            visible_path(target, resolution.permission) if target else ""
        )
        node.shortcut_opens = opens_as(user, resolution) or ""
        if resolution.state == ShortcutState.OK:
            node.shortcut_title = _("Shortcut to /%(path)s") % {
                "path": node.shortcut_target_path
            }
        elif resolution.state == ShortcutState.TRASHED:
            node.shortcut_title = _("The original is in the trash.")
        else:
            node.shortcut_title = _("The original is no longer available.")
    return nodes


def build_breadcrumbs(folder, user=None):
    """Build breadcrumb trail from the root to *folder*.

    The ancestors are the ones *user* may see (``visible_ancestors``):
    a folder shared with them starts its trail at the highest folder they can
    open, under their own root rather than the group's.
    """

    def _crumb(f):
        return {
            "label": f.name,
            "url": f"/files/{f.uuid}",
            "uuid": f.uuid,
            "icon": f.icon or "folder",
            "icon_color": f.color or "text-warning",
            "data": {"drop-folder": str(f.uuid), "drop-folder-name": f.name},
        }

    permission = get_permission(user, folder) if user else None
    ancestors = visible_ancestors(user, folder, permission) if user else []
    breadcrumbs = [_crumb(f) for f in ancestors]
    breadcrumbs.append(_crumb(folder))

    if folder.group_id and reads_full_path(permission):
        breadcrumbs.insert(0, {"label": _("Groups"), "icon": "users"})
    else:
        breadcrumbs.insert(0, _root_crumb())
    return breadcrumbs


def _root_crumb():
    """The user's root: a drop target like any folder, with an empty id."""
    return {
        "label": _("My Files"),
        "url": "/files",
        "icon": "hard-drive",
        "data": {"drop-folder": ""},
    }


def _query_flag(request, name):
    return str(request.GET.get(name, "")).lower() in {"1", "true", "yes"}


def _resolve_listing(request, folder=None, is_trash_view=False):
    """Which listing a request names: ``(active_tag, active_special, current_folder)``.

    At most one of the three is set, and none of them for the user's root.
    Raises ``Http404`` for a tag that is not the user's or a folder they
    cannot open.
    """
    active_tag = None
    if not is_trash_view and request.GET.get("tag"):
        tag_uuid = parse_uuid_or_none(request.GET["tag"])
        if tag_uuid is not None:
            active_tag = Tag.objects.filter(owner=request.user, uuid=tag_uuid).first()
        if active_tag is None:
            raise Http404
    if active_tag is not None:
        return active_tag, None, None
    if is_trash_view:
        return None, "trash", None
    for special in LISTING_VIEWS:
        if _query_flag(request, special):
            return None, special, None
    if not folder:
        return None, None, None
    current_folder = listing_service.listable_folder(request.user, folder)
    if not current_folder:
        raise Http404
    return None, None, current_folder


def _present_nodes(user, nodes, limit=None):
    """The first *limit* rows of *nodes*, each loaded with what its row or
    card reads; every row without a limit."""
    favorite_subquery = FileFavorite.objects.filter(
        owner=user,
        file_id=OuterRef("pk"),
    )
    nodes = with_scan(
        with_sensitivity(nodes.select_related("media_info"))
        .annotate(
            is_favorite=Exists(favorite_subquery),
        )
        .prefetch_related(viewer_file_tags(user))
    )
    nodes = list(nodes if limit is None else nodes[:limit])
    for node in nodes:
        # Read up to four times per row by the listing, and each call ranks
        # every viewer: resolved once here instead.
        node.viewable = node.is_viewable()
        viewer = _viewer_class(node) if node.viewable else None
        node.viewer_slug = viewer.slug if viewer else ""
    present_shortcuts(user, nodes)
    return nodes


def _file_prefs(files_settings):
    file_prefs = files_settings.get("preferences") or {}
    return file_prefs if isinstance(file_prefs, dict) else {}


def _listing_view_mode(file_prefs):
    """The mode a listing is rendered in.

    One only: a large folder costs the browser as much to bind as it has
    markup, and the toggle is rare enough to be a re-render.
    """
    view_mode = file_prefs.get("defaultViewMode")
    if not isinstance(view_mode, str) or view_mode not in VIEW_MODES:
        return "list"
    return view_mode


def _default_ordering(file_prefs):
    """The ``ordering`` the Default sort preference stands for."""
    field = file_prefs.get("defaultSort")
    if not isinstance(field, str) or field not in listing_service.SORTS:
        return listing_service.DEFAULT
    return f"-{field}" if file_prefs.get("defaultSortDir") == "desc" else field


def _open_listing(request, folder=None, is_trash_view=False):
    """The listing a request names, read with the user's preferences:
    ``(listing, files_settings, file_prefs)``.

    Raises ``Http404`` as ``_resolve_listing`` does, and ``InvalidListing``
    on a filter or an ordering the listing cannot read.
    """
    active_tag, active_special, current_folder = _resolve_listing(
        request, folder=folder, is_trash_view=is_trash_view
    )
    files_settings = get_module_settings(request.user, "files")
    file_prefs = _file_prefs(files_settings)
    listing = Listing(
        request,
        ListingView(tag=active_tag, special=active_special, folder=current_folder),
        default_ordering=_default_ordering(file_prefs),
        show_hidden=file_prefs.get("showHiddenFiles") is True,
    )
    return listing, files_settings, file_prefs


def _listing_url(request, **params):
    """The listing's own URL with *params*, each replacing the value the
    request had: what a request added to read a part of it (a page, a few
    nodes, the file the viewer shows) left out."""
    query = request.GET.copy()
    for key in LISTING_REQUEST_PARAMS:
        query.pop(key, None)
    for key, value in params.items():
        query[key] = value
    encoded = query.urlencode()
    return f"{request.path}?{encoded}" if encoded else request.path


def _rows(request, listing, nodes, limit):
    """The first *limit* rows of *nodes*, and what the listing needs to read
    the ones after them: the URL of the next page and the cursor that ends
    this one, both empty once nothing comes after. Then the cursor of the
    last row is the listing's end, which a refresh re-renders up to."""
    rows = _present_nodes(request.user, nodes, limit + 1)
    if len(rows) <= limit:
        return {
            "nodes": rows,
            "listing_more_url": "",
            "listing_cursor": "",
            "listing_end": listing.cursor_of(rows[-1]) if rows else "",
        }
    rows = rows[:limit]
    cursor = listing.cursor_of(rows[-1])
    return {
        "nodes": rows,
        # The order the cursor was cut in, which a change of the Default sort
        # made meanwhile would otherwise replace.
        "listing_more_url": _listing_url(
            request, after=cursor, ordering=listing.ordering
        ),
        "listing_cursor": cursor,
        "listing_end": "",
    }


def _first_rows(request, listing):
    """The rows a render of the listing starts with: a page, or every row up
    to the ``?until=`` cursor or to the file ``?open=`` names when there are
    more, so a re-render keeps what the page had loaded and the viewer finds
    the file it opens. A cursor left by another order is a first page.
    """
    nodes = listing.nodes()
    bound = None
    if request.GET.get("until"):
        try:
            bound = listing.up_to(request.GET["until"])
        except InvalidListing:
            bound = None
    opened = parse_uuid_or_none(request.GET.get("open"))
    if bound is None and opened is not None:
        node = nodes.filter(pk=opened).first()
        if node is not None:
            bound = listing.up_to(listing.cursor_of(node))
    limit = PAGE_SIZE
    if bound is not None:
        limit = max(limit, nodes.filter(bound).count())
    return _rows(request, listing, nodes, limit)


def _listing_query(listing):
    """The listing as a request names it in its body (``query``), for what
    acts on every node it holds: ``ListingQuerySerializer`` reads it back."""
    view = listing.view
    query = {}
    if view.tag is not None:
        query["tag"] = str(view.tag.pk)
    elif view.special:
        query["view"] = view.special
    elif view.folder is not None:
        query["folder"] = str(view.folder.pk)
    filters = listing.filters
    if filters.get("q"):
        query["q"] = filters["q"]
    if filters.get("node_type"):
        query["node_type"] = list(dict.fromkeys(filters["node_type"]))
    if filters.get("favorite") is not None:
        query["favorite"] = filters["favorite"]
    if filters.get("with_tag"):
        query["with_tag"] = [str(tag) for tag in dict.fromkeys(filters["with_tag"])]
    if listing.ordering != listing_service.DEFAULT:
        query["ordering"] = listing.ordering
    query["include_hidden"] = listing.show_hidden
    return query


def _listing_readme(listing):
    """The README of the folder *listing* shows, None for any other view."""
    if listing.view.folder is None:
        return None
    return find_readme(listing.base())


def _readme_box(request, readme, content_url=None, page_url=""):
    """What folder_readme.html shows of *readme*: the file as its own viewer
    renders it, read-only. Nothing of an empty one, and the box without its
    text past ``README_MAX_BYTES``.

    *page_url* is where a public link shows the file on its own; without one
    the file opens in the viewer of the file browser."""
    box = {
        "readme": None,
        "readme_url": page_url,
        "readme_html": "",
        "readme_version": readme_version(readme),
    }
    if readme is None or not readme.size:
        return box
    if readme.size > README_MAX_BYTES:
        return {**box, "readme": readme}
    viewer = MarkdownViewer(readme)
    viewer._user_can_edit = False
    viewer._embedded = True
    viewer._content_url = content_url
    try:
        html = viewer.render(request)
    except OSError as exc:
        logger.warning(
            "README %s cannot be read: %s", scrub(readme.content.name), scrub(exc)
        )
        return box
    return {**box, "readme": readme, "readme_html": html}


def _listing_summary(listing, readme):
    """What the footer and the toolbar say of the whole listing, *readme*
    being its ``_listing_readme``."""
    folder_stats = listing.totals()
    total = (
        folder_stats["folder_count"]
        + folder_stats["file_count"]
        + folder_stats["shortcut_count"]
    )
    is_filtered = listing.is_filtered
    tags = listing.tags()
    return {
        "folder_stats": folder_stats,
        "listing_total": total,
        "is_filtered": is_filtered,
        "filtered_count": listing.filtered_count() if is_filtered and total else total,
        "listing_query": _listing_query(listing),
        "listing_tags": tags,
        "readme_version": readme_version(readme),
        "is_trash_view": listing.in_trash,
    }


def _listing_state(request, listing):
    """The toolbar's controls as the listing applies its query string, read
    from the validated filters so any spelling the server accepts shows."""
    filters = listing.filters
    node_types = set(filters.get("node_type") or [])
    if filters.get("favorite"):
        type_filter = "favorites"
    elif node_types == {File.NodeType.FILE}:
        type_filter = "files"
    elif node_types == {File.NodeType.FOLDER}:
        type_filter = "folders"
    else:
        type_filter = "all"
    ordering = listing.ordering
    return {
        "q": request.GET.get("q", ""),
        "type": type_filter,
        "tags": [str(uuid) for uuid in dict.fromkeys(filters.get("with_tag") or [])],
        "sort": ordering.removeprefix("-"),
        "dir": "desc" if ordering.startswith("-") else "asc",
        "explicit_sort": bool(request.GET.get("ordering")),
    }


def _listing_page_response(request, folder=None, is_trash_view=False):
    """The page that comes after ``?after=``: what the listing appends as it
    scrolls."""
    listing, _settings, file_prefs = _open_listing(
        request, folder=folder, is_trash_view=is_trash_view
    )
    nodes = listing.nodes().filter(listing.after(request.GET["after"]))
    return render(
        request,
        "files/ui/partials/listing_page.html",
        {
            **_rows(request, listing, nodes, PAGE_SIZE),
            "view_mode": _listing_view_mode(file_prefs),
            "is_trash_view": is_trash_view,
        },
    )


def _requested_nodes(request):
    """The UUIDs a ``?nodes=<uuid>,...`` request names, None when malformed."""
    uuids = [
        parse_uuid_or_none(value) for value in request.GET.get("nodes", "").split(",")
    ]
    if None in uuids or len(uuids) > LISTING_NODES_LIMIT:
        return None
    return uuids


def _listing_nodes_response(request, folder=None, is_trash_view=False):
    """A few nodes of a listing, each rendered as the listing renders it,
    with the node listed right before it, and the footer they leave.

    The page puts each one after that node, in place of the item it had
    for it, and drops the ones the answer leaves out: a push or an action
    changes a few nodes, and the rest of the listing is neither rendered
    nor bound again. ``?until=`` is the cursor of the last row the page
    holds, so a node that now comes after it is left out too, for a later
    page to bring. The request is the listing's own: a node the user cannot
    see, one of another folder and one that does not exist are all left
    out the same way.
    """
    uuids = _requested_nodes(request)
    if uuids is None:
        return HttpResponseBadRequest()
    listing, _settings, file_prefs = _open_listing(
        request, folder=folder, is_trash_view=is_trash_view
    )
    nodes = listing.nodes().filter(pk__in=uuids)
    if request.GET.get("until"):
        nodes = nodes.filter(listing.up_to(request.GET["until"]))
    rows = _present_nodes(request.user, nodes)
    for node in rows:
        node.listed_after = listing.predecessor(node) or ""
    return render(
        request,
        "files/ui/partials/listing_nodes.html",
        {
            **_listing_summary(listing, _listing_readme(listing)),
            "nodes": rows,
            "view_mode": _listing_view_mode(file_prefs),
            "current_folder": listing.view.folder,
        },
    )


def _sidebar_context(user):
    """What the sidebar and the page's dialogs list, whatever the page shows."""
    group_folders = (
        user_group_files_qs(user)
        .filter(
            parent__isnull=True,
            node_type=File.NodeType.FOLDER,
        )
        .select_related("group")
        .name_ordered()
    )
    # Groups without a folder yet (for "Create group folder" action)
    groups_with_folders = group_folders.values_list("group_id", flat=True)
    return {
        "group_folders": group_folders,
        "available_groups": user.groups.exclude(id__in=groups_with_folders).order_by(
            Lower("name")
        ),
        "pinned_folders": visible_pins(user),
        "webdav_folders": {
            "personal": webdav_namespace.PERSONAL,
            "groups": webdav_namespace.GROUPS,
            "shared": webdav_namespace.SHARED,
        },
    }


def _table_controls(files_settings):
    table_controls = files_settings.get("table_controls")
    return table_controls if isinstance(table_controls, dict) else None


def _build_context(request, folder=None, is_trash_view=False):
    listing, files_settings, file_prefs = _open_listing(
        request, folder=folder, is_trash_view=is_trash_view
    )
    active_tag = listing.view.tag
    active_special = listing.view.special
    current_folder = listing.view.folder
    is_tag_view = active_tag is not None
    is_shared_view = active_special == "shared"
    is_favorites_view = active_special == "favorites"
    is_recent_view = active_special == "recent"
    files_root = _root_crumb()
    breadcrumbs = [files_root]

    SPECIAL_VIEWS = {
        "shared": {"label": _("Shared with me"), "icon": "share-2"},
        "trash": {"label": _("Trash"), "icon": "trash-2"},
        "favorites": {"label": _("Favorites"), "icon": "star"},
        "recent": {"label": _("Recent"), "icon": "clock"},
    }
    if is_tag_view:
        breadcrumbs = [
            files_root,
            {"label": active_tag.name, "icon": active_tag.icon or "tag"},
        ]
    elif active_special:
        breadcrumbs = [files_root, SPECIAL_VIEWS[active_special]]
    elif current_folder:
        breadcrumbs = build_breadcrumbs(current_folder, user=request.user)

    VIEW_META = {
        "shared": (
            _("Shared with me"),
            _("Nothing shared with you"),
            _("Files others share with you will appear here."),
        ),
        "trash": (
            _("Trash"),
            _("Trash is empty"),
            _("Items you delete stay here for a while."),
        ),
        "favorites": (
            _("Favorites"),
            _("No favorites yet"),
            _("Star files or folders to see them here."),
        ),
        "recent": (
            _("Recent"),
            _("No recent files"),
            _("Files you create or edit will show up here."),
        ),
    }
    current_view_url = _view_url(active_tag, active_special, current_folder)
    if is_tag_view:
        page_title = active_tag.name
        empty_title = _("No files with this tag")
        empty_message = _("Tag a file from its properties panel to see it here.")
    elif active_special:
        page_title, empty_title, empty_message = VIEW_META[active_special]
    elif current_folder:
        page_title = current_folder.name
        empty_title = None
        empty_message = None
    else:
        page_title = _("My Files")
        empty_title = None
        empty_message = None

    sidebar = _sidebar_context(request.user)
    pinned_folder_ids = [p.folder_id for p in sidebar["pinned_folders"]]

    parent_url = breadcrumbs[-2].get("url", "/files") if len(breadcrumbs) >= 2 else None

    # Determine which sidebar item should be active.
    # Breadcrumb dicts include 'uuid' for each folder entry, so we can
    # resolve group-root and pinned-ancestor without walking parent FKs.
    if is_tag_view:
        sidebar_active = f"tag:{active_tag.uuid}"
    elif active_special:
        sidebar_active = active_special
    elif current_folder and current_folder.group_id:
        # breadcrumbs[0] = "Groups" header, breadcrumbs[1] = group root folder
        sidebar_active = f"group:{breadcrumbs[1]['uuid']}"
    elif current_folder:
        # Check if current folder or any ancestor is a pinned folder.
        # Iterate self → root (reversed) to find the deepest pinned ancestor.
        pinned_ids = set(pinned_folder_ids) if pinned_folder_ids else set()
        sidebar_active = "root"
        for bc in reversed(breadcrumbs):
            bc_uuid = bc.get("uuid")
            if bc_uuid and bc_uuid in pinned_ids:
                sidebar_active = f"pinned:{bc_uuid}"
                break
    else:
        sidebar_active = "root"

    breadcrumb_collapse = file_prefs.get("breadcrumbCollapse", 4)
    view_mode = _listing_view_mode(file_prefs)

    readme = _listing_readme(listing)

    return {
        **sidebar,
        **_first_rows(request, listing),
        **_listing_summary(listing, readme),
        **_readme_box(request, readme),
        "listing_state": _listing_state(request, listing),
        "current_folder": current_folder,
        "breadcrumbs": breadcrumbs,
        "is_favorites_view": is_favorites_view,
        "is_recent_view": is_recent_view,
        "is_shared_view": is_shared_view,
        "is_tag_view": is_tag_view,
        "is_root_view": (
            not current_folder
            and not is_favorites_view
            and not is_recent_view
            and not is_trash_view
            and not is_shared_view
            and not is_tag_view
        ),
        "page_title": page_title,
        "current_view_url": current_view_url,
        "empty_title": empty_title,
        "empty_message": empty_message,
        "parent_url": parent_url,
        "sidebar_active": sidebar_active,
        "breadcrumb_collapse": breadcrumb_collapse,
        "view_mode": view_mode,
        "nodes_refresh_limit": LISTING_NODES_LIMIT,
        "file_prefs": file_prefs,
        "table_controls": _table_controls(files_settings),
    }


def _browser_response(request, folder=None, is_trash_view=False):
    """The file browser, or the part of its listing an Alpine request reads.

    Without ``X-Alpine-Request`` it is the whole page; a page of the listing
    (``?after=``) and a few of its nodes (``?nodes=``) are partials of their
    own; any other Alpine request gets the browser, from which alpine-ajax
    takes what it targets - the whole of it on a navigation, the listing's
    body and footer on a filter or a refresh.

    A query string the listing cannot read answers 400 to the page asking
    for a part of it; a link carrying one opens the listing without it.
    """
    alpine = request.headers.get("X-Alpine-Request")
    try:
        if alpine and "after" in request.GET:
            return _listing_page_response(request, folder, is_trash_view)
        if alpine and "nodes" in request.GET:
            return _listing_nodes_response(request, folder, is_trash_view)
        context = _build_context(request, folder=folder, is_trash_view=is_trash_view)
    except InvalidListing:
        if alpine:
            return HttpResponseBadRequest()
        return redirect(
            _view_url(
                *_resolve_listing(request, folder=folder, is_trash_view=is_trash_view)
            )
        )
    if alpine:
        return render(request, "files/ui/index.html#folder-browser", context)
    context["storage_gauge"] = personal_gauge(request.user)
    return render(request, "files/ui/index.html", context)


SPECIAL_VIEW_URLS = {
    "shared": "/files?shared=1",
    "trash": "/files/trash",
    "favorites": "/files?favorites=1",
    "recent": "/files?recent=1",
}


def _view_url(tag=None, special=None, folder=None):
    """The address of the listing of *tag*, *special* or *folder* - the
    user's root without any - with none of its filters, sort or paging.

    Built from the rows the request resolved to, never from the request's
    own path or query: it is where a link the listing cannot read redirects.
    """
    if tag is not None:
        return f"/files?tag={tag.uuid}"
    if special:
        return SPECIAL_VIEW_URLS[special]
    if folder is not None:
        return f"/files/{folder.uuid}"
    return "/files"


@prefetchable
@login_required
@ensure_csrf_cookie
def index(request, folder=None):
    """File browser view with optional folder navigation."""
    return _browser_response(request, folder=folder)


@login_required
@ensure_csrf_cookie
def trash(request):
    """Trash view for deleted files and folders."""
    return _browser_response(request, is_trash_view=True)


def _sent_page(request, queryset, param):
    """The first rows of *queryset*, as many as the *param* of the address
    asks for, and what the list needs to show more of them."""
    try:
        limit = max(int(request.GET.get(param, "")), SENT_PAGE_SIZE)
    except ValueError:
        limit = SENT_PAGE_SIZE
    total = queryset.count()
    more = request.GET.copy()
    more.pop("open", None)
    more[param] = min(limit, total) + SENT_PAGE_SIZE
    return {
        "rows": list(queryset[: min(limit, total)]),
        "total": total,
        "more_url": f"{request.path}?{more.urlencode()}" if total > limit else "",
    }


def _shared_by_me_lists(request):
    """The shares the user made and the public links on what they own, each
    row with its file prepared as a listing prepares it. The ``q`` of the
    address narrows both, as it does in the API."""
    user = request.user
    asked = {"q": request.GET.get("q", "")}
    share_filter = SentShareFilter(asked, sent_shares(user), request=request)
    link_filter = ShareLinkFilter(asked, owned_share_links(user), request=request)
    query = (
        share_filter.form.cleaned_data.get("q", "") if share_filter.is_valid() else ""
    )
    links = link_filter.qs
    share_page = _sent_page(
        request,
        share_filter.qs.select_related(
            "shared_with", "shared_with_group", "shared_with_project"
        ).order_by("-created_at", "-pk"),
        "shares",
    )
    link_page = _sent_page(request, links.order_by("-created_at", "-pk"), "links")
    rows = [*share_page["rows"], *link_page["rows"]]
    nodes = {
        node.pk: node
        for node in _present_nodes(
            user,
            File.objects.filter(pk__in={row.file_id for row in rows}).select_related(
                "parent", "group"
            ),
        )
    }
    for page in (share_page, link_page):
        # A file deleted since its row was read took the row with it.
        page["rows"] = [row for row in page["rows"] if row.file_id in nodes]
        for row in page["rows"]:
            row.file = nodes[row.file_id]
    return {
        "sent_shares": share_page,
        "sent_links": link_page,
        "sent_query": query,
        # Every expired link is revoked, so not offered over a part of them.
        "expired_link_count": 0
        if query
        else links.filter(expires_at__lte=timezone.now()).count(),
    }


@login_required
@ensure_csrf_cookie
def shared_by_me(request):
    """Everything the user handed out: the shares they made and the public
    links on their files, each to change or revoke."""
    files_settings = get_module_settings(request.user, "files")
    file_prefs = _file_prefs(files_settings)
    title = _("Shared by me")
    context = {
        **_shared_by_me_lists(request),
        **_sidebar_context(request.user),
        "is_shared_by_me_view": True,
        "page_title": title,
        "breadcrumbs": [_root_crumb(), {"label": title, "icon": "share"}],
        "breadcrumb_collapse": file_prefs.get("breadcrumbCollapse", 4),
        "current_view_url": request.path,
        "parent_url": reverse("files_ui:index"),
        "sidebar_active": "shared_by_me",
        "file_prefs": file_prefs,
        "table_controls": _table_controls(files_settings),
    }
    if request.headers.get("X-Alpine-Request"):
        return render(request, "files/ui/index.html#folder-browser", context)
    context["storage_gauge"] = personal_gauge(request.user)
    return render(request, "files/ui/index.html", context)


@login_required
def properties(request, uuid):
    """Return file/folder properties partial for the properties modal."""
    from django.db.models import Sum

    # Try as owner first, then as shared recipient
    file_obj = (
        File.objects.select_related("owner")
        .filter(uuid=uuid, deleted_at__isnull=True)
        .first()
    )
    if not file_obj:
        raise Http404

    perm = get_permission(request.user, file_obj)
    if perm is None:
        raise Http404
    is_owner = perm >= FilePermission.MANAGE

    is_favorite = FileFavorite.objects.filter(
        owner=request.user, file=file_obj
    ).exists()

    is_pinned = False
    if file_obj.node_type == File.NodeType.FOLDER:
        is_pinned = PinnedFolder.objects.filter(
            owner=request.user, folder=file_obj
        ).exists()

    # For folders, get children count and total size
    children_count = 0
    total_size = 0
    if file_obj.node_type == File.NodeType.FOLDER:
        children = File.objects.filter(parent=file_obj, deleted_at__isnull=True)
        children_count = children.count()
        total_size = (
            File.objects.filter(
                file_obj._descendant_filter(include_self=False),
                deleted_at__isnull=True,
                node_type=File.NodeType.FILE,
            ).aggregate(total=Sum("size"))["total"]
            or 0
        )

    # Shares (files only, owner sees full list)
    shares = []
    if is_owner and file_obj.node_type == File.NodeType.FILE:
        shares = list(
            FileShare.objects.filter(file=file_obj)
            .select_related("shared_with", "shared_with_group", "shared_with_project")
            .order_by("created_at")
        )

    # Share links exist for folders too (drop boxes), owner sees stats
    share_links = []
    if is_owner:
        share_links = list(
            FileShareLink.objects.filter(file=file_obj).order_by("-created_at")
        )

    # Tags - only personal files can be tagged (FileTagView scopes writes to
    # user_files_qs), so shared/group items don't get the tag editor.
    can_tag = file_obj.owner_id == request.user.id and file_obj.group_id is None
    file_tags = []
    if can_tag:
        file_tags = [
            {
                "uuid": str(ft.tag.uuid),
                "name": ft.tag.name,
                "icon": ft.tag.icon,
                "color": ft.tag.color,
                "source": ft.source,
            }
            for ft in file_obj.file_tags.select_related("tag").order_by(
                Lower("tag__name")
            )
        ]

    present_shortcuts(request.user, [file_obj])

    PERMISSION_LABELS = {
        FilePermission.VIEW: (_("Read only"), False),
        FilePermission.WRITE: (_("Read & write"), True),
        FilePermission.EDIT: (_("Full access"), True),
    }
    perm_label, perm_is_write = PERMISSION_LABELS.get(perm, (None, False))

    return render(
        request,
        "files/ui/partials/properties_content.html",
        {
            "sections": render_properties_sections(request, request.user, file_obj),
            "file": file_obj,
            "file_path": visible_path(file_obj, perm),
            "is_owner": is_owner,
            "can_customize_icon": ActionRegistry.is_action_available(
                "customize_icon", request.user, file_obj, permission=perm
            ),
            "is_favorite": is_favorite,
            "is_pinned": is_pinned,
            "children_count": children_count,
            "total_size": total_size,
            "shares": shares,
            "permission_label": perm_label,
            "permission_is_write": perm_is_write,
            "share_links": share_links,
            "can_tag": can_tag,
            "file_tags": file_tags,
        },
    )


@login_required
def storage(request, uuid=None):
    """Storage analysis partial for a folder, or the personal root."""
    folder = None
    if uuid is not None:
        folder = File.objects.filter(
            uuid=uuid, deleted_at__isnull=True, node_type=File.NodeType.FOLDER
        ).first()
        if folder is None or get_permission(request.user, folder) is None:
            raise Http404
    category = request.GET.get("category") or None
    if category is not None and category not in CATEGORY_META:
        raise Http404
    query = (request.GET.get("q") or "").strip()[:QUERY_MAX_LENGTH] or None

    # The dialog's links are real hrefs: opened on their own (new tab, reload)
    # they lead to the page that shows the dialog, not to a bare fragment.
    if not request.headers.get("X-Alpine-Request"):
        params = {"storage": folder.uuid if folder is not None else "root"}
        if category:
            params["storage_category"] = category
        if query:
            params["storage_q"] = query
        return redirect(f"/files?{urlencode(params)}")

    analysis = analyze_storage(request.user, folder, category=category, query=query)
    chart = donut_chart(
        [
            {"label": c["label"], "value": c["size"], "css_class": c["css_class"]}
            for c in analysis["categories"]
        ]
    )
    if folder is None:
        title = _("My Files")
        parent_url = None
    elif folder.group_id and folder.parent_id is None:
        title = folder.name
        parent_url = None
    else:
        title = folder.name
        parent_id = analysis["folder"]["parent"]
        parent_url = f"/files/storage/{parent_id}" if parent_id else "/files/storage"
    base_url = (
        f"/files/storage/{folder.uuid}" if folder is not None else "/files/storage"
    )
    active_category = next(
        (c for c in analysis["categories"] if c["key"] == category), None
    )
    can_empty_trash = folder is None
    cleanup = analysis["cleanup"]
    can_free_space = analysis["can_clean"] and bool(
        (can_empty_trash and analysis["trash"]["count"])
        or cleanup["extra_copies"]["count"]
        or cleanup["optimizable"]["count"]
    )
    gauge = None
    if analysis["quota_used"] is not None:
        gauge = StorageGauge(
            used=analysis["quota_used"],
            trashed=analysis["trash"]["size"],
            quota=analysis["quota"],
        )
    return render(
        request,
        "files/ui/partials/storage_analysis.html",
        {
            "analysis": analysis,
            "chart": chart,
            "title": title,
            "folder": folder,
            "parent_url": parent_url,
            "base_url": base_url,
            "active_category": active_category,
            "gauge": gauge,
            "can_empty_trash": can_empty_trash,
            "can_free_space": can_free_space,
            "query_suffix": f"?q={quote(query)}" if query else "",
            "query_param": f"&q={quote(query)}" if query else "",
        },
    )


@login_required
def storage_usage(request):
    """The sidebar's storage figures, read again when the total moves."""
    return render(
        request,
        "files/ui/partials/storage_usage.html",
        {"storage_gauge": personal_gauge(request.user)},
    )


@login_required
def events(request, uuid):
    """Return just the events timeline partial for the right properties panel.

    Loaded by alpine-ajax for the initial fetch, "Load more" clicks, and
    action-filter changes. Params:
    - ``limit`` (int, default 15, capped at MAX_EVENTS_LIMIT)
    - ``action`` (str, one of FileEvent.Action values; invalid/empty = no filter)
    Offset is always 0 so the swap is idempotent.
    """
    from workspace.files.models import FileEvent

    file_obj = File.objects.filter(uuid=uuid, deleted_at__isnull=True).first()
    if not file_obj:
        raise Http404
    permission = get_permission(request.user, file_obj)
    if permission is None:
        raise Http404

    try:
        events_limit = int(request.GET.get("limit", INITIAL_EVENTS_LIMIT))
    except TypeError, ValueError:
        events_limit = INITIAL_EVENTS_LIMIT
    events_limit = max(INITIAL_EVENTS_LIMIT, min(events_limit, MAX_EVENTS_LIMIT))

    action_filter = request.GET.get("action", "").strip()

    from workspace.files.services.events import events_for_file, readable_events

    base_qs = events_for_file(file_obj, permission)
    # The dropdown only offers filters that yield matches on this file:
    # one query for the distinct action codes, then translated to grouped
    # (category, [(value, label), ...]) tuples by the model.
    available_action_codes = list(base_qs.values_list("action", flat=True).distinct())
    # Drop the filter when it points at an action this file has never
    # seen - keeps the dropdown selection consistent with the offered
    # options instead of leaving it on a phantom value.
    if action_filter not in available_action_codes:
        action_filter = ""
    grouped_actions = FileEvent.grouped_actions(only=available_action_codes)
    events_qs = base_qs.filter(action=action_filter) if action_filter else base_qs
    file_events = readable_events(events_qs[:events_limit], permission)
    total_event_count = events_qs.count()

    # Pre-build the swap URLs so the template doesn't thread filter +
    # limit through filter chains. ``refresh_url`` keeps the user's
    # current filter and currently-loaded count. ``load_more_url`` is
    # None when no further page is available - either everything fits
    # already, or the request hit the server cap and the explainer
    # branch will render instead.
    base_url = f"/files/{file_obj.uuid}/events"
    action_qs = f"&action={action_filter}" if action_filter else ""
    refresh_url = f"{base_url}?limit={events_limit}{action_qs}"
    load_more_url = None
    if total_event_count > events_limit and events_limit < MAX_EVENTS_LIMIT:
        load_more_url = f"{base_url}?limit={events_limit + 15}{action_qs}"

    return render(
        request,
        "files/ui/partials/_events_list.html",
        {
            "file": file_obj,
            "file_events": file_events,
            "events_limit": events_limit,
            "max_events_limit": MAX_EVENTS_LIMIT,
            "action_filter": action_filter,
            "grouped_actions": grouped_actions,
            "total_event_count": total_event_count,
            "refresh_url": refresh_url,
            "load_more_url": load_more_url,
        },
    )


@login_required
def pinned_folders(request):
    """Return pinned folders partial for Alpine AJAX loading."""
    pinned_qs = visible_pins(request.user)

    return render(
        request,
        "files/ui/partials/pinned_folders.html",
        {
            "pinned_folders": pinned_qs,
        },
    )


@login_required
def group_folders_sidebar(request):
    """Return group folders partial for Alpine AJAX refresh."""
    group_folders = (
        user_group_files_qs(request.user)
        .filter(
            parent__isnull=True,
            node_type=File.NodeType.FOLDER,
        )
        .select_related("group")
        .name_ordered()
    )

    groups_with_folders = group_folders.values_list("group_id", flat=True)
    available_groups = request.user.groups.exclude(id__in=groups_with_folders).order_by(
        Lower("name")
    )

    return render(
        request,
        "files/ui/partials/group_folders_refresh.html",
        {
            "group_folders": group_folders,
            "available_groups": available_groups,
        },
    )


def _viewer_class(file_obj):
    """The viewer that opens a file. A pinned viewer wins; an unknown pin
    degrades to content-based resolution rather than breaking the page."""
    return get_viewer_by_slug(file_obj.viewer) or ViewerRegistry.get_viewer(
        file_obj.type, file_obj.name
    )


def _viewer_query(user, file_obj):
    """Where a file's viewer opens: over the trash, its folder when the user
    can open it, their own files, or the files shared with them - the only
    listing that holds a file shared without its folder."""
    open_param = {"open": file_obj.uuid}
    if file_obj.deleted_at is not None:
        return reverse("files_ui:trash"), open_param
    parent = file_obj.parent
    if (
        parent is not None
        and parent.deleted_at is None
        and get_permission(user, parent) is not None
    ):
        return reverse("files_ui:folder", kwargs={"folder": parent.uuid}), open_param
    if file_obj.owner_id == user.pk and file_obj.group_id is None:
        return reverse("files_ui:index"), open_param
    return reverse("files_ui:index"), {"shared": 1, **open_param}


@login_required
def view_file(request, uuid):
    """
    Render file viewer HTML for a specific file.

    Returns the appropriate viewer HTML based on file MIME type.
    Used by the file viewer to load content via Alpine AJAX.
    """
    # A trashed file is previewed from the trash - read-only, since every
    # write refuses a trashed row.
    file_obj = File.objects.select_related("locked_by").filter(uuid=uuid).first()
    if not file_obj:
        raise Http404

    perm = trash_permission(request.user, file_obj)
    if perm is None:
        raise Http404

    # The panel is a fragment: opened on its own (new tab, reload) it leads to
    # the page that opens it in its viewer instead.
    if not request.headers.get("X-Alpine-Request"):
        page, params = _viewer_query(request.user, file_obj)
        return redirect(f"{page}?{urlencode(params)}")

    user_can_edit = perm >= FilePermission.WRITE and file_obj.deleted_at is None

    from workspace.files.services.scanning.policy import blocked_reason

    reason = blocked_reason(file_obj)
    if reason is not None:
        return HttpResponse(
            render_viewer_panel(
                format_html(
                    '<div data-viewer-blocked="1" hidden></div>'
                    '<inline-alert type="error" title="{}" message="{}"></inline-alert>',
                    _("Quarantined"),
                    _(
                        "The malware scanner flagged this file, so its "
                        "contents cannot be shown."
                    ),
                ),
                request,
            ),
            status=403,
        )

    # Only files can be viewed
    if file_obj.node_type != File.NodeType.FILE:
        return HttpResponse(
            render_viewer_panel(
                format_html(
                    '<div class="p-8 text-center text-error">{}</div>',
                    _("This is a folder, not a file."),
                ),
                request,
            ),
            status=400,
        )

    # Check if viewable
    if not file_obj.is_viewable():
        return HttpResponse(
            render_viewer_panel(
                format_html(
                    '<div class="p-8 text-center text-error">{}</div>',
                    _("No viewer available for %(name)s") % {"name": file_obj.name},
                ),
                request,
            ),
            status=400,
        )

    ViewerClass = _viewer_class(file_obj)

    if not ViewerClass:
        return HttpResponse(
            render_viewer_panel(
                format_html(
                    '<div class="p-8 text-center text-error">{}</div>',
                    _("No viewer available for %(name)s") % {"name": file_obj.name},
                ),
                request,
            ),
            status=400,
        )

    # Lock info for viewers
    lock_info = None
    if (
        user_can_edit
        and file_obj.is_locked()
        and file_obj.locked_by_id != request.user.pk
    ):
        lock_info = {
            "locked_by_username": file_obj.locked_by.username,
            "locked_by_id": file_obj.locked_by.pk,
        }

    # Render viewer with user_can_edit override
    viewer = ViewerClass(file_obj)
    viewer._user_can_edit = user_can_edit
    viewer._permission = perm
    viewer._lock_info = lock_info
    html = veil_sensitive(
        viewer.render(request), sensitive_level(file_obj), blur_preference(request.user)
    )

    return HttpResponse(
        render_viewer_panel(
            _viewer_format_marker(file_obj)
            + _viewer_location_marker(request.user, file_obj, perm)
            + html,
            request,
        )
    )


def _viewer_format_marker(file_obj):
    """The hidden element the viewer header reads the file's format from (``LOG``)."""
    return format_html(
        '<div hidden data-viewer-format="{}"></div>',
        format_name(file_obj.type or "", file_obj.name),
    )


def _viewer_location_marker(user, file_obj, permission):
    """The hidden element the viewer header reads the file's folder from.

    The folders are the ones *user* may see (``visible_ancestors``):
    a share recipient gets the shared folders under "Shared with me" and no
    link, since Files lists none of those folders' content for them.
    """
    if file_obj.deleted_at is not None:
        return ""
    ancestors = visible_ancestors(user, file_obj, permission)
    names = [folder.name for folder in ancestors]
    if not reads_full_path(permission):
        space, labels, url = "shared", [_("Shared with me"), *names], ""
    elif file_obj.group_id:
        space, labels = "group", names
        url = f"/files/{ancestors[-1].uuid}?open={file_obj.uuid}" if ancestors else ""
    else:
        space, labels = "personal", [_("My Files"), *names]
        folder = f"/{ancestors[-1].uuid}" if ancestors else ""
        url = f"/files{folder}?open={file_obj.uuid}"
    return format_html(
        '<div hidden data-viewer-location="{}" data-viewer-location-url="{}" '
        'data-viewer-location-space="{}"></div>',
        json.dumps(labels),
        url,
        space,
    )


@login_required
def file_previews(request):
    """A batch of <file-preview> slots for Files files, as the user sees them.

    ``?uuids=<uuid>,...&targets=<id>,...``: each preview comes back wrapped
    in the slot id it was asked for. A file the user may not reach comes
    back as nothing at all, like one that does not exist.
    """
    from django.template.loader import render_to_string

    from workspace.files.services import previews

    pairs = preview_targets(request)
    if pairs is None:
        return HttpResponseBadRequest()
    found = previews.previewable_files(request.user, [uuid for _, uuid in pairs])
    rendered = {}
    for target, file_uuid in pairs:
        if file_uuid not in found:
            continue
        state, file_obj = found[file_uuid]
        if state == previews.TRASHED:
            html = render_preview_placeholder(
                request,
                icon="trash-2",
                name=file_obj.name,
                message=_("This file is in the trash."),
                variant="trashed",
            )
        elif state == previews.QUARANTINED:
            html = render_preview_placeholder(
                request,
                icon="shield-alert",
                name=file_obj.name,
                message=_("The malware scanner blocked this file."),
                variant="blocked",
            )
        elif file_obj.node_type == File.NodeType.FOLDER:
            html = render_to_string(
                CARD_PREVIEW_TEMPLATE,
                preview_context(
                    file_obj,
                    content_url=None,
                    icon=file_obj.icon or "folder",
                    openable=False,
                ),
                request=request,
            )
        else:
            html = render_file_preview(
                request,
                file_obj,
                content_url=previews.content_url(file_obj),
                thumbnail_url=previews.thumbnail_url(file_obj),
                sensitive_level=file_obj.sensitive_level,
            )
        rendered[target] = html
    return previews_response(rendered)


@login_required
def file_card(request, uuid):
    """Return a compact file/note card partial for the hover popover."""
    file_obj = (
        File.objects.filter(uuid=uuid, deleted_at__isnull=True)
        .prefetch_related(viewer_file_tags(request.user))
        .first()
    )
    if not file_obj or not can_access(request.user, file_obj):
        raise Http404

    from workspace.files.services.excerpt import first_content_line
    from workspace.files.services.scanning.policy import is_blocked

    # An excerpt is a preview: a quarantined file owes the popover nothing.
    # The template drops the paragraph entirely on an empty string.
    first_line = "" if is_blocked(file_obj) else first_content_line(file_obj)

    return render(
        request,
        "files/ui/partials/file_card.html",
        {
            "file": file_obj,
            "first_line": first_line,
        },
    )


@dataclass(frozen=True)
class _SharedBrowse:
    """What the visitor chose on a public listing, which every link the page
    builds carries on: the presentation they picked (None leaves each
    folder to its own, see ``_shared_folder_view``) and the order.

    A value that names nothing on offer falls back to the default rather
    than erroring: both only ever change how the page looks.
    """

    view: str | None = None
    ordering: str = SHARED_DEFAULT_ORDERING

    @classmethod
    def from_request(cls, request):
        view = request.GET.get("view")
        ordering = request.GET.get("ordering")
        return cls(
            view=view if view in ("list", "grid") else None,
            ordering=(
                ordering if ordering in SHARED_ORDERINGS else SHARED_DEFAULT_ORDERING
            ),
        )

    def query(self, **params):
        query = {key: value for key, value in params.items() if value}
        if self.view:
            query["view"] = self.view
        if self.ordering != SHARED_DEFAULT_ORDERING:
            query["ordering"] = self.ordering
        return query


def _shared_page_url(path, browse, **params):
    """A link back to *path* (the share page itself), carrying *browse*.

    Used for folder navigation, breadcrumbs, the view toggle and the sort
    menu, so a presentation and an order chosen once survive every link.
    """
    query = browse.query(**params)
    return f"{path}?{urlencode(query)}" if query else path


def _shared_action_url(token, suffix, **params):
    """A public API URL (download/thumbnail) for *token*."""
    qs = urlencode(params)
    return f"/api/v1/files/shared/{token}{suffix}" + (f"?{qs}" if qs else "")


def _shared_breadcrumbs(root, node, path, browse):
    """Trail from the link's own root down to *node* - never above it."""
    trail = []
    current = node
    while current is not None and current.pk != root.pk:
        trail.append(current)
        current = current.parent
    trail.append(root)
    trail.reverse()

    crumbs = [
        {
            "label": n.name,
            "url": _shared_page_url(path, browse, node=n.uuid),
        }
        for n in trail[:-1]
    ]
    crumbs.append({"label": trail[-1].name})
    return crumbs


def _shared_children(link, folder, ordering=SHARED_DEFAULT_ORDERING):
    """What the public listing shows of *folder*, in *ordering*.

    The same namespace predicate resolve_within uses, so a row can never be
    listed and then 404 when the visitor opens it.
    """
    return (
        File.objects.filter(
            tree_q(link.file.owner_id, link.file.group_id),
            parent=folder,
            deleted_at__isnull=True,
        )
        .exclude(node_type=File.NodeType.SHORTCUT)
        .order_by(
            Case(When(node_type=File.NodeType.FOLDER, then=Value(0)), default=Value(1)),
            *SHARED_ORDERINGS[ordering],
        )
    )


def _shared_file_siblings(link, target, path, browse):
    """Previous and next file around *target* in its folder's listing order.

    Files only, folders are never a neighbour, and only inside the share:
    a file shared on its own has no folder to walk. Returns
    ``(prev_url, next_url, position, total)`` with empty URLs at the ends
    and zeros when there is nothing to walk.
    """
    if target.node_type == File.NodeType.FOLDER or target.pk == link.file.pk:
        return "", "", 0, 0
    uuids = list(
        _shared_children(link, target.parent_id, browse.ordering)
        .filter(node_type=File.NodeType.FILE)
        .values_list("uuid", flat=True)
    )
    try:
        index = uuids.index(target.uuid)
    except ValueError:
        return "", "", 0, 0

    def url_for(i):
        if not 0 <= i < len(uuids):
            return ""
        return _shared_page_url(path, browse, node=uuids[i])

    return url_for(index - 1), url_for(index + 1), index + 1, len(uuids)


def _resolve_shared_target(link, request):
    """The node ``?node=<uuid>`` names, or *link*'s own root when absent.

    Callers must only reach this once the read and password gates are open -
    resolving earlier would let a request probe the subtree before either
    gate ran. ``resolve_within`` answers 404 uniformly for "outside the
    subtree", "does not exist" and "trashed", for a file or a folder alike.
    """
    node_param = request.GET.get("node")
    if not node_param:
        return link.file

    node = resolve_within(link, node_param)
    if node is None:
        raise Http404
    return node


def _shared_folder_view(link, folder):
    """The presentation *folder* opens in when the visitor picked none: the
    grid when most of its files are photos or videos, the list otherwise."""
    counts = _shared_children(link, folder).aggregate(
        files=Count("pk", filter=Q(node_type=File.NodeType.FILE)),
        media=Count(
            "pk",
            filter=Q(node_type=File.NodeType.FILE, category__in=SHARED_GRID_CATEGORIES),
        ),
    )
    return "grid" if counts["media"] * 2 > counts["files"] else "list"


def _shared_ordering_labels():
    """What the sort menu of the public listing calls each order."""
    return {
        "name": _("Name (A to Z)"),
        "-name": _("Name (Z to A)"),
        "-modified": _("Newest first"),
        "modified": _("Oldest first"),
        "-size": _("Largest first"),
        "size": _("Smallest first"),
    }


def _shared_page_number(request):
    """The listing page ``?page=`` asks for; 1 for anything but a number."""
    try:
        return max(1, int(request.GET.get("page", 1)))
    except ValueError:
        return 1


def _shared_folder_listing_context(link, current, request, browse):
    """One page of *current*'s children, ``SHARED_FOLDER_PAGE_SIZE`` long,
    in the visitor's order and narrowed to the names holding ``?q=``.

    Every entry's ``url`` reopens the share page at that node through
    ``?node=`` - a folder to browse into or a file to view, both handled by
    the same parameter the page itself reads. Never adds ``path``: the
    public page must not be able to leak an in-tree path, and every field
    here is a primitive - the row partials shared with the authenticated
    browser only ever see those, never the File model itself.
    """
    token = link.token
    path = request.path
    query = request.GET.get("q", "").strip()[:SHARED_SEARCH_MAX_LENGTH]
    rows = _shared_children(link, current, browse.ordering)
    if query:
        rows = rows.filter(name__ficontains=query)
    total = rows.count()
    page_count = max(1, -(-total // SHARED_FOLDER_PAGE_SIZE))
    page = min(_shared_page_number(request), page_count)
    offset = (page - 1) * SHARED_FOLDER_PAGE_SIZE
    # with_scan avoids a query per row when is_quarantined() below reads the
    # scan verdict.
    children = list(
        with_scan(with_sensitivity(rows))[offset : offset + SHARED_FOLDER_PAGE_SIZE]
    )

    def page_url(number):
        if not 1 <= number <= page_count:
            return ""
        return _shared_page_url(
            path,
            browse,
            node=current.uuid,
            q=query,
            page=number if number > 1 else None,
        )

    entries = []
    for node in children:
        is_dir = node.node_type == File.NodeType.FOLDER
        if is_dir:
            icon = node.icon or "folder"
            icon_color = node.color or "text-warning"
        else:
            icon = get_icon(node.type or "")
            icon_color = get_color(node.type or "")
        entries.append(
            {
                "uuid": node.uuid,
                "name": node.name,
                "is_folder": is_dir,
                "has_thumbnail": node.has_thumbnail,
                "icon": icon,
                "icon_color": icon_color,
                "size": None if is_dir else node.size,
                "modified": node.updated_at,
                "is_quarantined": False if is_dir else node.is_quarantined(),
                "sensitive_level": node.sensitive_level or 0,
                "url": _shared_page_url(path, browse, node=node.uuid),
                "download_url": (
                    None
                    if is_dir
                    else _shared_action_url(token, "/download", file=node.uuid)
                ),
                "thumbnail_url": (
                    versioned_thumbnail_url(
                        _shared_action_url(token, "/thumbnail", file=node.uuid),
                        node,
                    )
                    if node.has_thumbnail
                    else None
                ),
            }
        )

    in_folder = {"node": current.uuid, "q": query}
    return {
        "entries": entries,
        "view_mode": browse.view or _shared_folder_view(link, current),
        "search_query": query,
        "total": total,
        "page": page,
        "page_count": page_count,
        "first_index": offset + 1,
        "last_index": offset + len(entries),
        "prev_page_url": page_url(page - 1),
        "next_page_url": page_url(page + 1),
        "ordering_choices": [
            {
                "label": label,
                "url": _shared_page_url(
                    path, _SharedBrowse(browse.view, key), **in_folder
                ),
                "active": key == browse.ordering,
            }
            for key, label in _shared_ordering_labels().items()
        ],
        "clear_search_url": _shared_page_url(path, browse, node=current.uuid),
        "list_view_url": _shared_page_url(
            path, _SharedBrowse("list", browse.ordering), **in_folder
        ),
        "grid_view_url": _shared_page_url(
            path, _SharedBrowse("grid", browse.ordering), **in_folder
        ),
        "archive_url": _shared_action_url(token, "/download", file=current.uuid),
        # What the search form sends back besides the text.
        "search_params": browse.query(node=current.uuid),
    }


@ensure_csrf_cookie
def shared_file_view(request, token):
    """Public page for a share link: a folder listing, a file viewer, or a
    drop zone, depending on the link's mode and the resolved ``?node=``
    target.

    A file reached inside a shared folder goes through the exact same
    ``resolve_within`` gate as the link's own root, so the viewer, the
    quarantine card and the download link all key off the *resolved* target
    - never off ``link.file`` - and a file inside a shared folder renders
    exactly like a file shared on its own.
    """
    link = (
        FileShareLink.objects.select_related("file", "created_by")
        .filter(token=token, file__deleted_at__isnull=True)
        .first()
    )
    if not link:
        raise Http404

    if link.is_expired:
        return render(
            request,
            "files/ui/shared_page.html",
            {"expired": True, "share_token": token},
        )

    password_verified = link.has_password and access_token_opens(
        link, presented_access_token(request, link)
    )
    unlocked = not link.has_password or password_verified
    browse = _SharedBrowse.from_request(request)

    # Every gate the full page enforces (read allowed, password satisfied)
    # must hold before ?node= is even looked at: mode drop never resolves
    # it, and a locked link leaves the target at the link's own root.
    target = link.file
    if link.allows_read and unlocked:
        target = _resolve_shared_target(link, request)

    is_folder = target.node_type == File.NodeType.FOLDER

    # The viewers inline the blob into the page (TextViewer and MarkdownViewer
    # emit the decoded bytes straight into the template), so the policy has to
    # be consulted before rendering rather than only on the content endpoint.
    # A folder is not a scannable blob, so the policy simply does not apply.
    from workspace.files.services.scanning.policy import blocked_reason

    quarantine_reason = None if is_folder else blocked_reason(target)

    show_content = link.allows_read and unlocked
    show_listing = show_content and is_folder
    show_viewer = show_content and not is_folder
    # Root-scoped, not target-scoped: the dropzone always uploads into
    # link.file (see SharedFolderUploadView._store), never into whatever
    # subfolder is currently browsed, so its visibility must not depend on
    # ?node= - it is page chrome, not part of the navigable content.
    show_dropzone = link.allows_upload
    # Drops land in the folder on screen, and a file open in the viewer is
    # not a folder: the upload endpoint 404s a file node, so the zone gets
    # the folder the file sits in. Upload links are folder-only, so that
    # parent is always inside the share.
    drop_folder = target
    if show_dropzone and not is_folder:
        drop_folder = target.parent

    # Render viewer HTML if accessible. ViewerRegistry has nothing to render
    # for a folder, so skip it entirely rather than looking up a viewer class
    # that will never match.
    viewer_html = ""
    new_tab_url = None
    if show_viewer and quarantine_reason is None:
        ViewerClass = get_viewer_by_slug(target.viewer) or (
            ViewerRegistry.get_viewer(target.type, target.name) if target.type else None
        )
        if ViewerClass:
            viewer = ViewerClass(target)
            viewer._user_can_edit = False
            viewer._content_url = _shared_action_url(
                token, "/content", file=target.uuid
            )
            new_tab_url = viewer.new_tab_url(viewer._content_url)
            # Blurred as by default, whoever is signed in: shared_base.html
            # blurs the listing the same way.
            viewer_html = veil_sensitive(
                viewer.render(request), sensitive_level(target), DEFAULT_BLUR
            )

    # No download link for a quarantined file: the endpoint refuses it anyway,
    # and offering the button would only produce a 403 the visitor cannot act on.
    download_url = None
    if show_viewer and quarantine_reason is None:
        download_url = _shared_action_url(token, "/download", file=target.uuid)

    # A file-only link has nothing to navigate from - the target IS the
    # root - so it gets no breadcrumb, matching the standalone file page it
    # used to be. Any other case (a folder root, or a node reached through
    # ?node=) shows the trail down from the root.
    breadcrumbs = None
    if show_content and not (target.pk == link.file.pk and not is_folder):
        breadcrumbs = _shared_breadcrumbs(link.file, target, request.path, browse)

    parent_url = ""
    if breadcrumbs and len(breadcrumbs) >= 2:
        parent_url = breadcrumbs[-2]["url"]

    prev_url = next_url = ""
    sibling_position = sibling_total = 0
    if show_viewer:
        prev_url, next_url, sibling_position, sibling_total = _shared_file_siblings(
            link, target, request.path, browse
        )

    context = {
        "share_token": token,
        "link": link,
        "target": target,
        "is_folder": is_folder,
        "breadcrumbs": breadcrumbs,
        "parent_url": parent_url,
        "current_view_url": request.get_full_path(),
        "prev_url": prev_url,
        "next_url": next_url,
        "sibling_position": sibling_position,
        "sibling_total": sibling_total,
        "show_listing": show_listing,
        "show_viewer": show_viewer,
        "show_dropzone": show_dropzone,
        "drop_folder": drop_folder,
        "viewer_html": viewer_html,
        "quarantine_reason": quarantine_reason,
        "needs_password": link.has_password and not password_verified,
        "expired": False,
        "download_url": download_url,
        "new_tab_url": new_tab_url,
    }
    if show_dropzone:
        ceiling = settings.FILES_DROP_MAX_FILE_BYTES
        context["max_file_bytes"] = min(link.max_file_bytes or ceiling, ceiling)

    if show_listing:
        context.update(_shared_folder_listing_context(link, target, request, browse))
        # What a search or a later page shows is rows to go through.
        if not context["search_query"] and context["page"] == 1:
            readme = find_readme(_shared_children(link, target))
            if readme is not None:
                context.update(
                    _readme_box(
                        request,
                        readme,
                        content_url=_shared_action_url(
                            token, "/content", file=readme.uuid
                        ),
                        page_url=_shared_page_url(
                            request.path, browse, node=readme.uuid
                        ),
                    )
                )

    # A listing is entirely server-rendered here, so this is the only place
    # that would ever count it. A viewer target must not record here too:
    # SharedFileContentView already records when it actually serves the
    # bytes the viewer requests, and recording on both would count one visit
    # to a single-file link twice.
    if show_listing:
        _record_access(link)

    if show_content and request.headers.get("X-Alpine-Request"):
        return render(request, "files/ui/shared_page.html#shared-content", context)

    return render(request, "files/ui/shared_page.html", context)


_EBOOK_SOURCE_MAX_LENGTH = 2048


def _site_path(value):
    """*value* when it is a path on this site (``/api/...``), else None."""
    if (
        not value
        or len(value) > _EBOOK_SOURCE_MAX_LENGTH
        or not value.startswith("/")
        or not url_has_allowed_host_and_scheme(value, allowed_hosts=set())
    ):
        return None
    return value


@require_GET
@xframe_options_sameorigin
@csp(settings.FILES_EBOOK_READER_CSP)
def ebook_reader(request):
    """The e-book reader, a page of its own that the viewer panel frames.

    It holds no data: ``?src=`` is the content URL the hosting viewer already
    hands the browser, fetched by the page with the visitor's own cookies, so
    a public link's visitor reads through it as well as a signed-in user.
    The page exists apart from the viewer panel for its Content-Security-
    Policy (``FILES_EBOOK_READER_CSP``), which is what stops a book's scripts.
    """
    src = _site_path(request.GET.get("src", ""))
    if src is None:
        raise Http404
    return render(
        request,
        "files/ui/ebook_reader.html",
        {
            "src": src,
            "name": request.GET.get("name", "")[:255],
            "max_bytes": settings.FILES_EBOOK_READER_MAX_BYTES,
        },
    )
