"""Hiding photos, videos and folders from one user's photo library.

What is hidden stays where it is in Files: a ``HiddenFile`` row only takes it
out of what ``queries.library_files`` returns to that user.
"""

from ..models import HiddenFile
from .library_figures import hidden_changed


def hide_files(user, files):
    """Hide *files* from *user*'s library; returns how many were not yet."""
    files = list(files)
    already = HiddenFile.objects.filter(owner=user, file__in=files).count()
    HiddenFile.objects.bulk_create(
        [HiddenFile(owner=user, file=file_obj) for file_obj in files],
        ignore_conflicts=True,
    )
    hidden_changed(user)
    return len(files) - already


def unhide_files(user, file_uuids):
    """Bring the files *file_uuids* names back into *user*'s library;
    returns how many were hidden. Uuids hidden by nobody are ignored, and so
    are files out of *user*'s reach: their rows stay, so the count cannot
    confirm such a file exists."""
    from ..queries import hideable_among

    reachable = [node.pk for node in hideable_among(user, file_uuids)]
    deleted, _ = HiddenFile.objects.filter(owner=user, file_id__in=reachable).delete()
    hidden_changed(user)
    return deleted
