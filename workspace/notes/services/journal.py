from workspace.common.uuids import parse_uuid_or_none
from workspace.files.models import File
from workspace.files.queries import user_files_qs
from workspace.users.services.settings import get_setting

_UNRESOLVED = object()


def journal_folder_id(user):
    """The UUID string of the user's Journal folder, or None when it is unset.

    Stored per user in ``notes.preferences.journalFolderUuid``.
    """
    prefs = get_setting(user, "notes", "preferences", default={}) or {}
    return prefs.get("journalFolderUuid") or None


def is_journal_note(user, file_obj, journal_folder=_UNRESOLVED) -> bool:
    """Return True iff file_obj is a non-deleted file directly inside the user's Journal folder.

    ``journal_folder`` is the user's ``journal_folder_id``, for a caller
    checking many files at once; it is read from the settings otherwise.
    If the pref is missing or empty, no file qualifies - callers should not
    fall back to ``_ensure_default_folders`` here (this helper is hot-path
    and side-effect free).
    """
    if file_obj is None:
        return False
    if getattr(file_obj, "node_type", None) != File.NodeType.FILE:
        return False
    if getattr(file_obj, "deleted_at", None) is not None:
        return False
    if getattr(file_obj, "parent_id", None) is None:
        return False

    if journal_folder is _UNRESOLVED:
        journal_folder = journal_folder_id(user)
    if not journal_folder:
        return False

    return str(file_obj.parent_id) == str(journal_folder)


# A day's note is named after its date (``2026-11-28.md``, what the journal
# creates). The pattern keeps the names whose fixed width makes their text
# order the date order, so a date range is a range of names.
JOURNAL_ENTRY_NAME = r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])\.md$"
JOURNAL_ENTRY_SUFFIX = ".md"


def journal_entries(user):
    """The notes of the user's Journal folder named after a day, oldest first.

    Empty when the Journal folder is unset or is not one of the user's own
    folders, which is the only place ``_ensure_default_folders`` keeps it.
    """
    journal_folder = parse_uuid_or_none(journal_folder_id(user))
    if journal_folder is None:
        return File.objects.none()
    return (
        user_files_qs(user)
        .filter(
            parent__in=user_files_qs(user).filter(
                uuid=journal_folder, node_type=File.NodeType.FOLDER
            ),
            node_type=File.NodeType.FILE,
            name__regex=JOURNAL_ENTRY_NAME,
        )
        .order_by("name", "pk")
    )


def journal_entry_name(day):
    """The name of the note of *day*, a ``date``."""
    return day.isoformat() + JOURNAL_ENTRY_SUFFIX


def journal_week_start(user):
    """The first day of the week of the journal calendar, 0 for Sunday.

    The user picks it once, in the calendar's preferences; Monday otherwise.
    """
    prefs = get_setting(user, "calendar", "preferences", default={}) or {}
    first_day = prefs.get("firstDay") if isinstance(prefs, dict) else None
    if (
        isinstance(first_day, int)
        and not isinstance(first_day, bool)
        and 0 <= first_day <= 6
    ):
        return first_day
    return 1
