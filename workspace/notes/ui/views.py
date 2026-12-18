from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.db.models.functions import Lower
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie

from workspace.common.prefetch import prefetchable
from workspace.common.uuids import parse_uuid_or_none
from workspace.files.models import File
from workspace.files.queries import user_files_qs, user_group_files_qs
from workspace.files.services import tree
from workspace.notes.services.journal import journal_week_start
from workspace.users.services.settings import get_setting, set_setting


def _get_root_folders(qs):
    """Get root-level folders with has_children flag, serializable as JSON."""
    child_exists = File.objects.filter(
        parent_id=OuterRef("pk"),
        node_type=File.NodeType.FOLDER,
        deleted_at__isnull=True,
    )
    roots = list(
        qs.filter(parent__isnull=True)
        .annotate(has_children=Exists(child_exists))
        .name_ordered()
        .values("uuid", "name", "icon", "color", "has_children")
    )
    for f in roots:
        f["uuid"] = str(f["uuid"])
    return roots


def _sidebar_context(user):
    personal_qs = user_files_qs(user).filter(node_type=File.NodeType.FOLDER)
    folders = _get_root_folders(personal_qs)

    group_qs = user_group_files_qs(user).filter(node_type=File.NodeType.FOLDER)
    group_folders = _get_root_folders(group_qs)

    # Groups without a root folder yet (for create dialog)
    group_root_ids = File.objects.filter(
        group__in=user.groups.all(),
        parent__isnull=True,
        deleted_at__isnull=True,
        node_type=File.NodeType.FOLDER,
    ).values_list("group_id", flat=True)
    available_groups = user.groups.exclude(id__in=group_root_ids).order_by(
        Lower("name")
    )

    return {
        "folders": folders,
        "group_folders": group_folders,
        "available_groups": available_groups,
    }


def _default_folders(user, prefs):
    """The Notes and Journal folders *prefs* or their names point to, None for a missing one."""
    folders = user_files_qs(user).filter(node_type=File.NodeType.FOLDER)

    # ``prefs`` may predate the API checking it: a malformed
    # ``defaultFolderUuid`` would otherwise crash the notes UI with
    # ValidationError -> 500 from UUIDField.to_python.
    notes_folder = None
    default_folder_uuid = parse_uuid_or_none(prefs.get("defaultFolderUuid"))
    if default_folder_uuid is not None:
        notes_folder = folders.filter(uuid=default_folder_uuid).first()
    if not notes_folder:
        notes_folder = folders.filter(name="Notes", parent__isnull=True).first()

    journal_folder = None
    journal_folder_uuid = parse_uuid_or_none(prefs.get("journalFolderUuid"))
    if journal_folder_uuid is not None:
        journal_folder = folders.filter(uuid=journal_folder_uuid).first()
    if not journal_folder and notes_folder:
        journal_folder = folders.filter(name="Journal", parent=notes_folder).first()

    return notes_folder, journal_folder


def _create_default_folders(user, prefs):
    """Create whichever of the Notes and Journal folders is missing; return both."""
    with transaction.atomic():
        # Looked up again in the transaction: on SQLite it only begins once
        # any other writer has committed, so a first visit running alongside
        # this one (a prefetch and its click) has created them by then.
        notes_folder, journal_folder = _default_folders(user, prefs)
        if not notes_folder:
            notes_folder = tree.create_folder(
                user,
                "Notes",
                icon="notebook-pen",
                color="primary",
                acting_user=user,
            )
        if not journal_folder:
            journal_folder = tree.create_folder(
                user,
                "Journal",
                parent=notes_folder,
                icon="book-open",
                color="success",
                acting_user=user,
            )
    return notes_folder, journal_folder


def _ensure_default_folders(user):
    """Find or create the Notes/Journal folder structure, return updated prefs.

    Once both folders exist it only reads: a page visit that opened a
    transaction would hold SQLite's write lock while it waits on the cache.
    """
    prefs = get_setting(user, "notes", "preferences", default={}) or {}
    notes_folder, journal_folder = _default_folders(user, prefs)
    changed = False
    if not notes_folder or not journal_folder:
        notes_folder, journal_folder = _create_default_folders(user, prefs)
        changed = True

    default_uuid = str(notes_folder.uuid)
    journal_uuid = str(journal_folder.uuid)
    if (
        prefs.get("defaultFolderUuid") != default_uuid
        or prefs.get("journalFolderUuid") != journal_uuid
    ):
        prefs["defaultFolderUuid"] = default_uuid
        prefs["journalFolderUuid"] = journal_uuid
        set_setting(user, "notes", "preferences", prefs)
        changed = True

    return prefs, changed


def _uuid_param(request, name):
    """The query param *name* as a canonical UUID string, or "" when absent or malformed."""
    value = parse_uuid_or_none(request.GET.get(name))
    return str(value) if value else ""


@prefetchable
@login_required
@ensure_csrf_cookie
def index(request):
    notes_prefs, _ = _ensure_default_folders(request.user)
    context = _sidebar_context(request.user)

    if request.headers.get("X-Alpine-Request"):
        return render(request, "notes/ui/partials/sidebar.html", context)

    allowed_views = (
        "all",
        "favorites",
        "recent",
        "journal",
        "folder",
        "tag",
        "group_folder",
        "graph",
    )
    view = request.GET.get("view")
    if view not in allowed_views:
        # No (or bogus) view in the URL: fall back to the saved default-view
        # preference. The template always passes initial_view to notesApp(),
        # so the pref has to be resolved here - client-side it would only
        # apply when no view is passed at all.
        default_view = notes_prefs.get("defaultView")
        view = default_view if default_view in allowed_views else "all"
    context["initial_view"] = view
    context["initial_id"] = _uuid_param(request, "folder") or _uuid_param(
        request, "tag"
    )
    context["initial_file"] = _uuid_param(request, "file")
    context["notes_prefs"] = notes_prefs
    context["week_start"] = journal_week_start(request.user)

    return render(request, "notes/ui/notes.html", context)
