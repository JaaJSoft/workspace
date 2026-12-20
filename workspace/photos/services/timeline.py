"""Page through the photo library in capture order.

The timeline reads newest first: dated photos by ``taken_at``, then the
Undated bucket by upload date. Pages are cut by keyset rather than offset, so
an upload landing while someone scrolls neither repeats nor skips a photo.

Photos are grouped by day, the days by month. A page runs on to the end of
the day it stops in, so a day is one group on screen however the pages fall;
the next page is appended after it and opens with the next day. Only a day
larger than ``DAY_OVERFLOW`` is cut, and the page continuing it opens with an
unlabelled group: the headers a page opens with are always decided against
the position it starts from, never repeated.

The Undated bucket has no days to group by. Its photos are laid out one by
one, so its pages simply go on filling the row the previous one stopped on.

A timeline opened on a date also pages the other way (``newer_page``): the
photos above the date, read up from it and laid out newest first, a page
the top of the grid grows by as the viewer scrolls up. A position is the
same cut both ways, so the two directions never overlap nor leave a gap.

Recently added (``recent_page``) pages the library the same way by upload
date, ``created_at``, under the days it was uploaded on: every file has one,
so it has no Undated bucket.

An album sorted by hand is paged the same way on another key, its items'
``position`` (see ``manual_page``): no dates, no groups, one flat run of
tiles in the order the album holds them.

A page that scrolled far off screen leaves the grid, and is read again when
it comes back into reach: every photo carries its own cursor, and a span
(``timeline_span``, ``recent_span``, ``manual_span``) is the photos between
two of them, both included, as the pages laid them out.
"""

import re
import uuid
from calendar import monthrange
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import takewhile

from django.db.models import (
    BooleanField,
    Case,
    Count,
    DateTimeField,
    Exists,
    F,
    IntegerField,
    OuterRef,
    Q,
    Subquery,
    Value,
    When,
)
from django.urls import reverse
from django.utils import timezone

from workspace.common.datetimes import localdate_or_utc
from workspace.common.uuids import UUID_PATTERN
from workspace.files.actions import ActionRegistry
from workspace.files.models import File, FileFavorite
from workspace.files.queries import get_permissions_bulk
from workspace.files.services.thumbnails.versions import versioned_thumbnail_url
from workspace.photos.models import AlbumItem, MediaItem
from workspace.photos.services.capture_details import can_edit_capture_details

PAGE_SIZE = 60
DAY_OVERFLOW = 500
# The most photos one read of a span answers: what the largest page holds.
SPAN_SIZE = PAGE_SIZE + DAY_OVERFLOW

UNDATED = "undated"

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# d: dated, u: undated (the timeline), a: added (Recently added).
_CURSOR_RE = re.compile(
    rf"^(?P<bucket>[dua])(?P<micros>-?\d{{1,20}})\.(?P<uuid>{UUID_PATTERN})$"
)
_MANUAL_CURSOR_RE = re.compile(
    rf"^m(?P<position>-?\d{{1,20}})\.(?P<uuid>{UUID_PATTERN})$"
)
_DATE_RE = re.compile(r"^(?P<year>\d{4})(?:-(?P<month>\d{2})(?:-(?P<day>\d{2}))?)?$")


@dataclass(frozen=True)
class Position:
    """Where a page starts: strictly after the last photo already shown.

    ``before`` bounds the sort key of the bucket (``taken_at`` for dated
    photos, the upload date for undated ones). ``after_uuid`` is set when the
    position continues a previous page and breaks ties at exactly ``before``;
    a position opened on a date has none, and starts a fresh section.
    """

    undated: bool = False
    before: datetime | None = None
    after_uuid: uuid.UUID | None = None

    @property
    def continues_page(self):
        return self.after_uuid is not None


START = Position()


def position_after(file_obj):
    """The position right after *file_obj* in timeline order."""
    taken_at = file_obj.media_item.taken_at
    if taken_at is None:
        return Position(
            undated=True, before=file_obj.created_at, after_uuid=file_obj.uuid
        )
    return Position(before=taken_at, after_uuid=file_obj.uuid)


def _added_after(file_obj):
    """The position right after *file_obj* in upload order."""
    return Position(before=file_obj.created_at, after_uuid=file_obj.uuid)


def _token(bucket, position):
    micros = (position.before - _EPOCH) // timedelta(microseconds=1)
    return f"{bucket}{micros}.{position.after_uuid}"


def _decode(raw, buckets):
    """The bucket and position of a cursor token whose bucket is one of
    *buckets*; ValueError otherwise."""
    match = _CURSOR_RE.match(raw or "")
    if match is None or match["bucket"] not in buckets:
        raise ValueError("malformed cursor")
    try:
        before = _EPOCH + timedelta(microseconds=int(match["micros"]))
    except OverflowError as exc:
        raise ValueError("cursor out of range") from exc
    return match["bucket"], Position(before=before, after_uuid=uuid.UUID(match["uuid"]))


def encode_cursor(file_obj):
    """The position right after *file_obj*, as a query-string token."""
    position = position_after(file_obj)
    return _token("u" if position.undated else "d", position)


def parse_cursor(raw):
    """Decode an ``encode_cursor`` token; ValueError when it is not one."""
    bucket, position = _decode(raw, "du")
    return Position(
        undated=bucket == "u", before=position.before, after_uuid=position.after_uuid
    )


def encode_recent_cursor(file_obj):
    """The position right after *file_obj* in upload order, as a token."""
    return _token("a", _added_after(file_obj))


def parse_recent_cursor(raw):
    """Decode an ``encode_recent_cursor`` token; ValueError when it is not
    one, a timeline cursor included."""
    return _decode(raw, "a")[1]


def parse_date_position(raw, tz):
    """The position that opens the timeline on a year, a month or a day.

    ``2024``, ``2024-07`` and ``2024-07-14`` show that period's photos first
    (the most recent at the top) and everything older below; ``undated`` opens
    the Undated bucket. Days are taken in *tz*. ValueError on anything else.
    """
    if raw == UNDATED:
        return Position(undated=True)
    match = _DATE_RE.match(raw or "")
    if match is None:
        raise ValueError("malformed date")
    year = int(match["year"])
    month = int(match["month"] or 1)
    start = date(year, month, int(match["day"] or 1))
    if match["day"]:
        last = start
    elif match["month"]:
        last = date(year, month, monthrange(year, month)[1])
    else:
        last = date(year, 12, 31)
    # A period running to the end of the calendar has nothing newer: it
    # opens at the top, where the photos past its last day are filed too.
    if last == date.max:
        return START
    end = last + timedelta(days=1)
    return Position(before=timezone.make_aware(datetime.combine(end, time.min), tz))


def with_timeline_fields(files_qs, user):
    """Load what a tile shows: the MediaItem and MediaInfo rows, the favorite
    star, and whether the file's folder is one the user can browse in Files
    (their own or one of their groups') or only the file itself was shared
    with them."""
    return files_qs.select_related("media_item", "media_info").annotate(
        is_favorite=Exists(
            FileFavorite.objects.filter(owner=user, file_id=OuterRef("pk"))
        ),
        in_browsable_folder=Case(
            When(
                Q(owner=user) | Q(group__in=user.groups.values("pk")),
                then=Value(True),
            ),
            default=Value(False),
            output_field=BooleanField(),
        ),
    )


def _tie_break(field):
    """What orders two files of the same *field*: their uuid, read on the
    MediaItem row next to a capture date, so that one index holds the whole
    order."""
    return "media_item__file_id" if field.startswith("media_item__") else "uuid"


def _after(field, position):
    """The rows after *position* in newest-first order.

    A cursor names its instant as a bound of its own, ahead of what breaks
    the tie: an index reads a range from a bound, never from an alternative,
    and would otherwise be read from the newest photo down to the cursor.
    """
    if position.before is None:
        return Q()
    if position.after_uuid is None:
        return Q(**{f"{field}__lt": position.before})
    return Q(**{f"{field}__lte": position.before}) & (
        Q(**{f"{field}__lt": position.before}) | Q(uuid__lt=position.after_uuid)
    )


def _newest_first(files_qs, field, position):
    return files_qs.filter(_after(field, position)).order_by(
        f"-{field}", f"-{_tie_break(field)}"
    )


def _ahead(field, position):
    """The rows ahead of *position* in newest-first order: what ``_after``
    leaves out."""
    if position.after_uuid is None:
        return Q(**{f"{field}__gte": position.before})
    return Q(**{f"{field}__gte": position.before}) & (
        Q(**{f"{field}__gt": position.before}) | Q(uuid__gt=position.after_uuid)
    )


def _oldest_first(files_qs, field, position):
    return files_qs.filter(_ahead(field, position)).order_by(field, _tie_break(field))


def _from(field, first):
    """The rows from the photo at *first* on, itself included, in
    newest-first order: ``_after`` with its photo."""
    return Q(**{f"{field}__lte": first.before}) & (
        Q(**{f"{field}__lt": first.before}) | Q(uuid__lte=first.after_uuid)
    )


def _up_to(field, last):
    """The rows down to the photo at *last*, itself included, in
    newest-first order."""
    return Q(**{f"{field}__gte": last.before}) & (
        Q(**{f"{field}__gt": last.before}) | Q(uuid__gte=last.after_uuid)
    )


def _newer(files_qs, position):
    """The photos ahead of *position* in timeline order, nearest first, as
    two querysets: the newer undated ones when it is in the Undated bucket,
    then the dated ones from the oldest up. Both empty at the start."""
    undated = files_qs.filter(media_item__taken_at__isnull=True)
    dated = files_qs.filter(media_item__taken_at__isnull=False)
    if not position.undated:
        if position.before is None:
            return undated.none(), dated.none()
        return undated.none(), _oldest_first(dated, "media_item__taken_at", position)
    if position.before is None:
        undated = undated.none()
    else:
        undated = _oldest_first(undated, "created_at", position)
    return undated, dated.order_by("media_item__taken_at", "media_item__file_id")


def _dated(files_qs, position):
    return _newest_first(
        files_qs.filter(media_item__taken_at__isnull=False),
        "media_item__taken_at",
        position,
    )


def _undated(files_qs, position):
    undated = files_qs.filter(media_item__taken_at__isnull=True)
    if position.undated:
        undated = undated.filter(_after("created_at", position))
    return undated.order_by("-created_at", "-uuid")


def _taken_at(photo):
    return photo.media_item.taken_at


def _uploaded_at(photo):
    return photo.created_at


def _on_the_day_of(instant, tz):
    """A test of whether an instant falls on the local day of *instant*.

    Made against the bounds of that day: an instant past the first or the
    last day a date holds (EXIF takes 9999:12:31) has no local time to
    compare, and belongs to that edge day (``localdate_or_utc``), which
    therefore has no bound on that side.
    """
    day = localdate_or_utc(instant, tz)
    start = timezone.make_aware(datetime.combine(day, time.min), tz)
    if day == date.max:
        return lambda other: start <= other
    end = timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min), tz)
    if day == date.min:
        return lambda other: other < end
    return lambda other: start <= other < end


def _to_end_of_day(ordered, field, count, tz):
    """The first *count* rows of *ordered*, then the rows after them whose
    *field* falls on the same local day as the last one, up to
    ``DAY_OVERFLOW`` more, as ``(pk, field)`` pairs.

    Keys and dates only, read in one pass. A whole library, one's own or a
    group's, is read from the index of its MediaItem rows and stops there
    (``queries.in_capture_order``). Any other scope is filtered on the files
    and ordered on their MediaItem, which no index serves together: each
    read in that order sorts the whole scope. The rows themselves are read
    for the keys kept (``_rows``).
    """
    keys = list(ordered.values_list("pk", field)[: count + DAY_OVERFLOW])
    kept = keys[:count]
    if len(kept) == count:
        on_its_day = _on_the_day_of(kept[-1][1], tz)
        kept += takewhile(lambda key: on_its_day(key[1]), keys[count:])
    return kept


def _rows(files_qs, keys, tiles, instant_of=_taken_at):
    """The files of *keys*, ``(pk, instant)`` pairs in page order, as
    *tiles* prepares them.

    Each file is looked up by its key and checked against *files_qs* on its
    own: applied to the whole query, the scope would have SQLite plan from
    the owner's files and read the library a second time. A file that left
    the scope since its key was read, or whose instant (*instant_of*) moved,
    is left out: the page ends at the file before it, and the file shows
    where it now belongs.
    """
    if not keys:
        return []
    listed = Exists(files_qs.filter(pk=OuterRef("pk")))
    found = tiles(File.objects.filter(listed, pk__in=[pk for pk, _ in keys]))
    by_key = {row.pk: row for row in found.order_by()}
    return [
        by_key[pk]
        for pk, instant in keys
        if pk in by_key and instant_of(by_key[pk]) == instant
    ]


def _has_newer(files_qs, position):
    undated, dated = _newer(files_qs, position)
    return undated.exists() or dated.exists()


def _has_more(files_qs, position):
    if position.undated:
        return _undated(files_qs, position).exists()
    return (
        _dated(files_qs, position).exists()
        or files_qs.filter(media_item__taken_at__isnull=True).exists()
    )


@dataclass
class TimelinePage:
    entries: list
    next_cursor: str | None
    photos: list
    # The page above this one (``newer_page``), on a timeline opened on a date.
    previous_cursor: str | None = None
    # On a span cut at ``SPAN_SIZE``, the cursor of the first photo left out.
    rest: str | None = None


def _with_cursors(photos, encode):
    """*photos*, each carrying in ``cursor`` its own place in the order
    *encode* writes: what a span is asked by, once its tile has left the grid."""
    for photo in photos:
        photo.cursor = encode(photo)
    return photos


def _cut(photos, keys, encode):
    """*photos*, read for *keys*, without the one past ``SPAN_SIZE`` that
    says a span holds more, and the cursor of that photo, or None."""
    if len(keys) <= SPAN_SIZE or not photos or photos[-1].pk != keys[-1][0]:
        return photos, None
    return photos[:-1], encode(photos[-1])


def timeline_page(files_qs, position, tz, tiles, *, page_size=None):
    """The page of *files_qs* starting at *position*, grouped in *tz*.

    *files_qs* is a library queryset (see ``queries.library_files``) already
    narrowed by the active filters. *tiles* prepares a queryset of files for
    display (``with_timeline_fields``): the photos the page keeps are read
    through it.
    """
    page_size = page_size or PAGE_SIZE
    keys = []
    if not position.undated:
        keys = _to_end_of_day(
            _dated(files_qs, position), "media_item__taken_at", page_size, tz
        )
    if len(keys) < page_size:
        undated = _undated(files_qs, position).values_list("pk", "media_item__taken_at")
        keys += list(undated[: page_size - len(keys)])
    photos = _with_cursors(_rows(files_qs, keys, tiles), encode_cursor)

    next_cursor = None
    if photos and _has_more(files_qs, position_after(photos[-1])):
        next_cursor = encode_cursor(photos[-1])
    # Nothing is above the start, and a page continuing another is below it.
    previous_cursor = None
    opened_on_a_date = position != START and not position.continues_page
    if opened_on_a_date and photos and _has_newer(files_qs, position_after(photos[0])):
        previous_cursor = encode_cursor(photos[0])
    return TimelinePage(
        entries=_entries(photos, position, tz),
        next_cursor=next_cursor,
        photos=photos,
        previous_cursor=previous_cursor,
    )


def newer_page(files_qs, position, tz, tiles, *, page_size=None):
    """The page of *files_qs* right above *position*, newest first.

    *position* is the first photo of the page below (``parse_cursor``). The
    page is read up from it and, like ``timeline_page``, runs on to the end
    of the day it stops in. Its headers are its own: the page below opened
    with them too, and the grid shows one of each where the two meet.
    *files_qs* and *tiles* are those of ``timeline_page``.
    """
    page_size = page_size or PAGE_SIZE
    undated, dated = _newer(files_qs, position)
    keys = list(undated.values_list("pk", "media_item__taken_at")[:page_size])
    if len(keys) < page_size:
        keys += _to_end_of_day(dated, "media_item__taken_at", page_size - len(keys), tz)
    photos = _with_cursors(_rows(files_qs, keys, tiles), encode_cursor)
    photos.reverse()
    previous_cursor = None
    if photos and _has_newer(files_qs, position_after(photos[0])):
        previous_cursor = encode_cursor(photos[0])
    return TimelinePage(
        entries=_entries(photos, START, tz),
        next_cursor=None,
        photos=photos,
        previous_cursor=previous_cursor,
    )


def recent_page(files_qs, position, tz, tiles, *, page_size=None):
    """The page of *files_qs* by upload date, newest first, starting at
    *position*, grouped by the day each file was uploaded in *tz*.

    *files_qs* and *tiles* are those of ``timeline_page``; a position comes
    from ``parse_recent_cursor``.
    """
    page_size = page_size or PAGE_SIZE
    ordered = _newest_first(files_qs, "created_at", position)
    keys = _to_end_of_day(ordered, "created_at", page_size, tz)
    photos = _with_cursors(
        _rows(files_qs, keys, tiles, instant_of=_uploaded_at), encode_recent_cursor
    )
    next_cursor = None
    if (
        photos
        and _newest_first(files_qs, "created_at", _added_after(photos[-1])).exists()
    ):
        next_cursor = encode_recent_cursor(photos[-1])
    return TimelinePage(
        entries=_entries(photos, position, tz, instant_of=_uploaded_at),
        next_cursor=next_cursor,
        photos=photos,
    )


def timeline_span(files_qs, first, last, tz, tiles, *, follows=None):
    """The photos of *files_qs* from the one at *first* to the one at *last*,
    both included: a stretch of the timeline the page let go, read again.

    *first* and *last* are the cursors of its two end photos
    (``parse_cursor``), which need not be there any more. Its headers are
    decided against *follows*, the cursor of the photo right before it on
    the page, and are its own without one, as a page opened on a date has
    them. Past ``SPAN_SIZE`` photos the span is cut, and ``rest`` is where
    to ask the remainder from. *files_qs* and *tiles* are those of
    ``timeline_page``.
    """
    keys = []
    if not first.undated:
        dated = files_qs.filter(_from("media_item__taken_at", first))
        if last.undated:
            # Every dated photo from there on: none of the undated ones.
            dated = dated.filter(media_item__taken_at__isnull=False)
        else:
            # The two ends are all that bounds the dates: named next to them,
            # "is dated" would be a second lower bound for SQLite to read
            # the index from, and that one is the oldest photo there is.
            dated = dated.filter(_up_to("media_item__taken_at", last))
        dated = dated.order_by("-media_item__taken_at", "-media_item__file_id")
        keys = list(dated.values_list("pk", "media_item__taken_at")[: SPAN_SIZE + 1])
    if last.undated and len(keys) <= SPAN_SIZE:
        undated = files_qs.filter(
            _up_to("created_at", last), media_item__taken_at__isnull=True
        )
        if first.undated:
            undated = undated.filter(_from("created_at", first))
        undated = undated.order_by("-created_at", "-uuid")
        keys += list(
            undated.values_list("pk", "media_item__taken_at")[
                : SPAN_SIZE + 1 - len(keys)
            ]
        )
    photos, rest = _cut(_rows(files_qs, keys, tiles), keys, encode_cursor)
    return TimelinePage(
        entries=_entries(photos, follows or START, tz),
        next_cursor=None,
        photos=_with_cursors(photos, encode_cursor),
        rest=rest,
    )


def recent_span(files_qs, first, last, tz, tiles, *, follows=None):
    """``timeline_span`` for Recently added: the photos between two cursors
    of ``parse_recent_cursor``, by upload date."""
    ordered = files_qs.filter(
        _from("created_at", first), _up_to("created_at", last)
    ).order_by("-created_at", "-uuid")
    keys = list(ordered.values_list("pk", "created_at")[: SPAN_SIZE + 1])
    photos, rest = _cut(
        _rows(files_qs, keys, tiles, instant_of=_uploaded_at),
        keys,
        encode_recent_cursor,
    )
    return TimelinePage(
        entries=_entries(photos, follows or START, tz, instant_of=_uploaded_at),
        next_cursor=None,
        photos=_with_cursors(photos, encode_recent_cursor),
        rest=rest,
    )


def mark_tile_actions(photos, user, permissions=None):
    """Set what each photo's tile offers: ``can_favorite``, as the files
    action registry decides, and ``can_edit_details``, as the date and place
    correction endpoint does.

    Asking the same rules as the endpoints keeps a tile from offering what
    they would refuse. Permissions are read in one pass for the whole page,
    unless the caller already has them.
    """
    if permissions is None:
        permissions = get_permissions_bulk(user, photos)
    for photo in photos:
        permission = permissions[photo.pk]
        photo.can_favorite = ActionRegistry.is_action_available(
            "toggle_favorite", user, photo, permission=permission
        )
        photo.can_edit_details = can_edit_capture_details(photo, permission)


def _album_urls(album, photo, download):
    """Where a tile reads a photo of *album* through the album: its
    thumbnail, the viewer panel, its bytes, and the download, empty when
    *download* is False."""
    args = [album.uuid, photo.uuid]
    return {
        "thumbnail": versioned_thumbnail_url(
            reverse("photo-album-item-thumbnail", args=args), photo
        ),
        "viewer": reverse("photos_ui:album_viewer", args=args),
        "content": reverse("photo-album-item-content", args=args),
        "download": reverse("photo-album-item-download", args=args) if download else "",
    }


def mark_album_tiles(photos, user, album, role):
    """Set what an album tile needs on each photo of a page of *album*.

    ``album_urls``: the viewer cannot open the file in Files, so the tile
    reads it through the album's endpoints (``_album_urls``) and offers no
    file action; None otherwise.
    ``removable``: *role* lets the viewer take it out of the album (any item
    for a manager or an owner, the ones they added for a contributor). The
    favorite star and the date correction are set as on the timeline, from the same permissions.
    """
    from workspace.photos.actions import AlbumActionRegistry
    from workspace.photos.queries import CONTRIBUTOR, MANAGER, OWNER

    permissions = get_permissions_bulk(user, photos)
    mark_tile_actions(photos, user, permissions)
    download = AlbumActionRegistry.is_action_available(
        "download", user, album, role=role
    )
    for photo in photos:
        photo.album_uuid = album.uuid
        photo.album_urls = None
        if permissions[photo.pk] is None:
            photo.album_urls = _album_urls(album, photo, download)
        photo.removable = role in (OWNER, MANAGER) or (
            role == CONTRIBUTOR and photo.album_added_by_id == user.pk
        )


def _entries(photos, position, tz, instant_of=_taken_at):
    """Month headers, day groups and undated photos, in display order.

    *instant_of* reads the instant a photo is grouped by; None files it
    under Undated.
    """
    previous_day = None
    if position.continues_page and not position.undated:
        previous_day = localdate_or_utc(position.before, tz)
    undated_open = position.undated and position.continues_page

    entries = []
    group = None
    for photo in photos:
        taken_at = instant_of(photo)
        if taken_at is None:
            if not undated_open:
                entries.append({"kind": "undated"})
                undated_open = True
            entries.append({"kind": "photo", "file": photo})
            continue
        day = localdate_or_utc(taken_at, tz)
        if group is None or day != group["date"]:
            if previous_day is None or (day.year, day.month) != (
                previous_day.year,
                previous_day.month,
            ):
                entries.append({"kind": "month", "date": day})
            group = {
                "kind": "day",
                "date": day,
                "continued": day == previous_day,
                "photos": [],
            }
            entries.append(group)
            previous_day = day
        group["photos"].append(photo)
    return entries


# The capture years compared in SQL, from next year back. A date out of
# them is rare (a scan of an old print, a camera clock left at 9999) and is
# dated in Python, one photo at a time.
YEARS_COMPARED = 100
_OUT_OF_RANGE = -1


@dataclass(frozen=True)
class LibraryCounts:
    """How many photos and videos a view of the library holds, by capture
    year: ``{(year, media_type): count}``, the year None for undated ones."""

    by_year: dict

    def types(self):
        """``{"photos": count, "videos": count}``."""
        return {
            "photos": self._count(MediaItem.MediaType.PHOTO),
            "videos": self._count(MediaItem.MediaType.VIDEO),
        }

    def _count(self, media_type):
        return sum(
            count for (_, kind), count in self.by_year.items() if kind == media_type
        )

    def years(self, media_type=None):
        """``[(year, count), ...]`` of *media_type*, every type for None, newest
        first, then ``(None, count)`` if undated."""
        counts = Counter()
        for (year, kind), count in self.by_year.items():
            if media_type is None or kind == media_type:
                counts[year] += count
        undated = counts.pop(None, 0)
        years = sorted(counts.items(), reverse=True)
        return [*years, (None, undated)] if undated else years


def library_counts(files_qs, tz):
    """Count the photos and videos of *files_qs* by capture year in *tz*, in
    one pass.

    Each date is compared in SQL with the first instant of each year, the
    newest first, rather than having its year extracted: on SQLite, a year
    extracted in a time zone calls into Python for every row.
    """
    newest = timezone.localtime(timezone.now(), tz).year + 1
    oldest = newest - YEARS_COMPARED + 1
    after = datetime(newest + 1, 1, 1, tzinfo=tz)
    before = datetime(oldest, 1, 1, tzinfo=tz)
    year = Case(
        When(media_item__taken_at__gte=after, then=Value(_OUT_OF_RANGE)),
        *(
            When(
                media_item__taken_at__gte=datetime(year, 1, 1, tzinfo=tz),
                then=Value(year),
            )
            for year in range(newest, oldest - 1, -1)
        ),
        When(media_item__taken_at__isnull=False, then=Value(_OUT_OF_RANGE)),
        default=None,
        output_field=IntegerField(),
    )
    # A date out of the window keeps its instant, to be dated in Python.
    outlier_at = Case(
        When(
            Q(media_item__taken_at__gte=after) | Q(media_item__taken_at__lt=before),
            then=F("media_item__taken_at"),
        ),
        default=None,
        output_field=DateTimeField(),
    )
    rows = (
        files_qs.annotate(year=year, outlier_at=outlier_at)
        .order_by()
        .values("year", "outlier_at", "media_item__media_type")
        .annotate(count=Count("pk"))
    )
    counts = Counter()
    for row in rows:
        year = row["year"]
        if year == _OUT_OF_RANGE:
            year = _local_year(row["outlier_at"], tz)
        counts[year, row["media_item__media_type"]] += row["count"]
    return LibraryCounts(dict(counts))


def _local_year(instant, tz):
    """The year of *instant* in *tz*, or in UTC past the first or the last
    day a date holds (EXIF takes 9999:12:31)."""
    return localdate_or_utc(instant, tz).year


def with_album_fields(files_qs, album):
    """Annotate each file of *album* with ``album_position``, its manual
    rank, and ``album_added_by_id``, who added it."""
    item = AlbumItem.objects.filter(album=album, file_id=OuterRef("pk"))
    return files_qs.annotate(
        album_position=Subquery(item.values("position")[:1]),
        album_added_by_id=Subquery(item.values("added_by")[:1]),
    )


def parse_manual_cursor(raw):
    """Decode a ``manual_page`` cursor as ``(position, uuid)``; ValueError
    when it is not one."""
    match = _MANUAL_CURSOR_RE.match(raw or "")
    if match is None:
        raise ValueError("malformed cursor")
    return int(match["position"]), uuid.UUID(match["uuid"])


def manual_page(files_qs, after=None, *, page_size=None):
    """The page of *files_qs* in album order, starting after *after*.

    *files_qs* carries ``album_position`` (``with_album_fields``) and the
    tile fields. *after* is a decoded cursor, None for the first page. Ties
    on a position, left by two concurrent adds, break on the file's uuid.
    """
    page_size = page_size or PAGE_SIZE
    ordered = files_qs.order_by("album_position", "uuid")
    if after is not None:
        position, after_uuid = after
        ordered = ordered.filter(
            Q(album_position__gt=position)
            | Q(album_position=position, uuid__gt=after_uuid)
        )
    rows = list(ordered[: page_size + 1])
    photos = _with_cursors(rows[:page_size], _manual_cursor)
    next_cursor = None
    if len(rows) > page_size:
        next_cursor = photos[-1].cursor
    return TimelinePage(
        entries=[{"kind": "photo", "file": photo} for photo in photos],
        next_cursor=next_cursor,
        photos=photos,
    )


def _manual_cursor(photo):
    return f"m{photo.album_position}.{photo.uuid}"


def manual_bound(files_qs, raw):
    """Decode a ``manual_page`` cursor as an end of a span: the photo it
    names, where the album holds it now.

    A move renumbers the album once it runs out of room between two items,
    so the position a cursor was written with may name another place by the
    time it is read. The photo is looked up among *files_qs*, the one of
    ``manual_page``: one the viewer cannot see, or that left the album, is
    no photo to them, and the cursor's own position stands for it.
    ValueError when *raw* is not such a cursor.
    """
    position, file_uuid = parse_manual_cursor(raw)
    current = (
        files_qs.filter(pk=file_uuid).values_list("album_position", flat=True).first()
    )
    return (position if current is None else current), file_uuid


def manual_span(files_qs, first, last):
    """The photos of *files_qs* in album order from *first* to *last*, both
    included: ``timeline_span`` for an album sorted by hand.

    *first* and *last* are ends decoded by ``manual_bound``; *files_qs* is
    the one of ``manual_page``.
    """
    (low, low_uuid), (high, high_uuid) = first, last
    ordered = files_qs.order_by("album_position", "uuid").filter(
        Q(album_position__gt=low) | Q(album_position=low, uuid__gte=low_uuid),
        Q(album_position__lt=high) | Q(album_position=high, uuid__lte=high_uuid),
    )
    rows = list(ordered[: SPAN_SIZE + 1])
    photos = _with_cursors(rows[:SPAN_SIZE], _manual_cursor)
    return TimelinePage(
        entries=[{"kind": "photo", "file": photo} for photo in photos],
        next_cursor=None,
        photos=photos,
        rest=_manual_cursor(rows[SPAN_SIZE]) if len(rows) > SPAN_SIZE else None,
    )
