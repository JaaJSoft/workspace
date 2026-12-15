"""The figures of the library's sidebar and header, kept between page loads.

Counting them reads every photo of the scope, which a large library pays on
each page. They change only when the library does, so they are kept under
the versions of what they are counted from (``common.cache.cached``):

- the tree the scope reads (``files/services/tree_versions.py``), moved by
  every write of a file in it, and by the photo library's own writes of the
  rows the figures read: an analysis, a capture date, a sensitivity level;
- the user's marks: the tags and favorites they put on files;
- what they hid from their library (``hidden_changed``).

The time zone and the blur preference are part of the key instead.

Only the user's own photos and a group's are kept. The shared scope and
"all" read other people's trees, which no version covers, so they are
counted on each load, as are a person's photos and the hidden ones.
"""

from django.contrib.auth.models import Group
from django.db.models.functions import Lower

from workspace.common.cache import cached, invalidate_tags
from workspace.files.models import Tag
from workspace.files.sensitivity import blur_from, blur_preference
from workspace.files.services.tree_versions import marks_tag, tree_tag
from workspace.photos.queries import (
    MINE,
    library_files,
    library_tags,
    media_type_counts,
)

from .preferences import shown_blurred
from .timeline import year_counts

# How long a figure a write forgot to move its version for can stay wrong.
FIGURES_TTL = 10 * 60


def hidden_tag(user_id):
    """The version tag of what *user_id* hid from their library."""
    return f"photos:hidden:user:{user_id}"


def hidden_changed(user):
    """Move the version of what *user* hid."""
    invalidate_tags(hidden_tag(user.pk))


def library_view(user, scope, *, favorites=False, tag=None, hidden=False):
    """The library in *scope* as a sidebar view narrows it, every media type,
    without what the Hide preference leaves out.

    *hidden* swaps the library for what the user hid from it.
    """
    files = library_files(user, scope, hidden=hidden, blurred=shown_blurred(user))
    if favorites:
        files = files.filter(favorites__owner=user)
    if tag is not None:
        files = files.filter(file_tags__tag=tag)
    return files


def of_media_type(files, media_type):
    """*files* of *media_type*, all of them for None."""
    if media_type is None:
        return files
    return files.filter(media_item__media_type=media_type)


def _kept(scope):
    return scope == MINE or isinstance(scope, Group)


def _versions(user, scope):
    tree = tree_tag(owner_id=user.pk) if scope == MINE else tree_tag(group_id=scope.pk)
    return [tree, marks_tag(user.pk), hidden_tag(user.pk)]


def _key(name, user, scope, *parts):
    """The key of figure *name* of *user*'s library in *scope*.

    Under the Hide preference what is left out depends on the level the blur
    preference starts at, so both are part of it.
    """
    blurred = shown_blurred(user)
    threshold = None if blurred is None else blur_from(blur_preference(user))
    where = MINE if scope == MINE else f"group:{scope.pk}"
    rest = ":".join(str(part) for part in parts)
    return f"photos:{name}:{user.pk}:{where}:{blurred}:{threshold}:{rest}"


def _view_parts(favorites, tag):
    return (bool(favorites), tag.pk if tag is not None else None)


def type_counts(user, scope, *, favorites=False, tag=None):
    """How many photos and videos ``library_view`` holds, as a dict."""
    if not _kept(scope):
        return _count_types(user, scope, favorites, tag)
    return _kept_type_counts(user, scope, favorites, tag)


def _count_types(user, scope, favorites, tag):
    return media_type_counts(library_view(user, scope, favorites=favorites, tag=tag))


@cached(
    key=lambda user, scope, favorites, tag: _key(
        "types", user, scope, *_view_parts(favorites, tag)
    ),
    ttl=FIGURES_TTL,
    tags=lambda user, scope, *_: _versions(user, scope),
)
def _kept_type_counts(user, scope, favorites, tag):
    return _count_types(user, scope, favorites, tag)


def capture_years(user, scope, tz, *, favorites=False, tag=None, media_type=None):
    """``[(year, count), ...]`` of ``library_view`` of *media_type*, capture
    years in *tz*, newest first, then ``(None, count)`` if undated."""
    if not _kept(scope):
        return _count_years(user, scope, tz, favorites, tag, media_type)
    return _kept_capture_years(user, scope, tz, favorites, tag, media_type)


def _count_years(user, scope, tz, favorites, tag, media_type):
    files = library_view(user, scope, favorites=favorites, tag=tag)
    return year_counts(of_media_type(files, media_type), tz)


@cached(
    key=lambda user, scope, tz, favorites, tag, media_type: _key(
        "years", user, scope, tz, media_type, *_view_parts(favorites, tag)
    ),
    ttl=FIGURES_TTL,
    tags=lambda user, scope, *_: _versions(user, scope),
)
def _kept_capture_years(user, scope, tz, favorites, tag, media_type):
    return _count_years(user, scope, tz, favorites, tag, media_type)


def sidebar_tags(user, scope):
    """The user's tags carried by a photo of their library in *scope*, by
    name, each with its ``photo_count``.

    Only the counts are kept: the tags are read again, so a renamed or
    deleted one shows as it is now.
    """
    if not _kept(scope):
        return list(library_tags(user, scope, blurred=shown_blurred(user)))
    counts = _kept_tag_counts(user, scope)
    tags = list(
        Tag.objects.filter(owner=user, pk__in=list(counts)).order_by(Lower("name"))
    )
    for tag in tags:
        tag.photo_count = counts[tag.pk]
    return tags


@cached(
    key=lambda user, scope: _key("tags", user, scope),
    ttl=FIGURES_TTL,
    tags=_versions,
)
def _kept_tag_counts(user, scope):
    return dict(
        library_tags(user, scope, blurred=shown_blurred(user)).values_list(
            "pk", "photo_count"
        )
    )
