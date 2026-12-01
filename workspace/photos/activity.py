"""Album activity for the activity feed: albums shared, photos added.

An addition is one event per album, contributor and day, never one per
photo: adding a trip's three hundred photos is one thing done. Every
reader, the user on their own feed included, only sees the albums they can
open themselves.
"""

from django.db.models import Count, Max, Q
from django.db.models.functions import TruncDate
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from workspace.common.datetimes import local_date_range
from workspace.core.activity_registry import ActivityProvider


def _actor(user):
    if user is None:
        return None
    return {"id": user.pk, "username": user.username, "full_name": user.get_full_name()}


def _additions_description(count, title):
    return ngettext(
        "%(count)s photo to %(title)s", "%(count)s photos to %(title)s", count
    ) % {"count": count, "title": title}


class PhotosActivityProvider(ActivityProvider):
    @staticmethod
    def _is_own_view(user_id, viewer_id):
        """Whether *user_id* is looking at their own activity: callers pass no
        viewer for it, or the user themselves."""
        return user_id is not None and viewer_id in (None, user_id)

    def _album_filter(self, user_id, viewer_id):
        """Rows about albums the reader can open: the viewer, or the user
        themselves on their own feed, which drops the albums they were
        removed from or left with a group. Unfiltered for the feed of
        everyone read by nobody in particular.

        Built once per call: it reads the reader's projects."""
        reader_id = user_id if self._is_own_view(user_id, viewer_id) else viewer_id
        if reader_id is None:
            return Q()
        from django.contrib.auth import get_user_model

        from workspace.photos.queries import user_albums

        # The access helpers only read the pk: an unsaved stub spares a user fetch.
        reader = get_user_model()(pk=reader_id)
        return Q(album_id__in=user_albums(reader).values("pk"))

    def _shares(self, user_id, readable, exclude_actor_id=None):
        from workspace.photos.models import AlbumShare

        shares = AlbumShare.objects.filter(shared_by__isnull=False)
        if user_id is not None:
            shares = shares.filter(shared_by_id=user_id)
        if exclude_actor_id is not None:
            shares = shares.exclude(shared_by_id=exclude_actor_id)
        return shares.filter(readable)

    def _additions(self, user_id, readable, exclude_actor_id=None):
        """The album items, grouped by album, contributor and day.

        Only the items every member sees (live, out of quarantine, and
        vouched for by their contributor): a count must not reveal photos the
        reader cannot open.
        """
        from workspace.files.services.scanning.policy import (
            blocked_scans_qs,
            blocked_statuses,
        )
        from workspace.photos.models import AlbumItem
        from workspace.photos.queries import vouched_items_q

        items = AlbumItem.objects.filter(
            vouched_items_q(), file__deleted_at__isnull=True
        )
        if blocked_statuses():
            items = items.exclude(file_id__in=blocked_scans_qs().values("file_id"))
        if user_id is not None:
            items = items.filter(added_by_id=user_id)
        if exclude_actor_id is not None:
            items = items.exclude(added_by_id=exclude_actor_id)
        return (
            items.filter(readable)
            .annotate(day=TruncDate("added_at"))
            .order_by()
            .values("album_id", "added_by_id", "day")
            .annotate(count=Count("pk"), at=Max("added_at"))
        )

    def get_daily_counts(self, user_id, date_from, date_to, *, viewer_id=None):
        start, end = local_date_range(date_from, date_to)
        readable = self._album_filter(user_id, viewer_id)
        counts = {}
        shares = (
            self._shares(user_id, readable)
            .filter(created_at__gte=start, created_at__lt=end)
            .annotate(day=TruncDate("created_at"))
            .order_by()
            .values("day")
            .annotate(count=Count("pk"))
        )
        for row in shares:
            counts[row["day"]] = counts.get(row["day"], 0) + row["count"]
        additions = self._additions(user_id, readable).filter(
            added_at__gte=start, added_at__lt=end
        )
        for row in additions:
            counts[row["day"]] = counts.get(row["day"], 0) + 1
        return counts

    def get_recent_events(
        self, user_id, limit=10, offset=0, *, viewer_id=None, exclude_actor_id=None
    ):
        from django.contrib.auth import get_user_model

        from workspace.photos.models import Album

        wanted = offset + limit
        readable = self._album_filter(user_id, viewer_id)
        shares = list(
            self._shares(user_id, readable, exclude_actor_id)
            .select_related("album", "shared_by")
            .order_by("-created_at")[:wanted]
        )
        additions = list(
            self._additions(user_id, readable, exclude_actor_id).order_by("-at")[
                :wanted
            ]
        )
        albums = Album.objects.in_bulk({row["album_id"] for row in additions})
        adders = get_user_model().objects.in_bulk(
            {row["added_by_id"] for row in additions}
        )

        events = [
            {
                "icon": "share-2",
                "label": _("Album shared"),
                "description": share.album.title,
                "timestamp": share.created_at,
                "url": reverse("photos_ui:album", args=[share.album_id]),
                "actor": _actor(share.shared_by),
            }
            for share in shares
        ]
        events += [
            {
                "icon": "image-plus",
                "label": _("Photos added"),
                "description": _additions_description(
                    row["count"], albums[row["album_id"]].title
                ),
                "timestamp": row["at"],
                "url": reverse("photos_ui:album", args=[row["album_id"]]),
                "actor": _actor(adders.get(row["added_by_id"])),
            }
            for row in additions
        ]
        events.sort(key=lambda event: event["timestamp"], reverse=True)
        return events[offset:wanted]

    def get_stats(self, user_id, *, viewer_id=None):
        # No stat card reads an album count: the dashboard and the settings
        # pages render every provider's stats, so a count would cost a
        # query on each of them for nothing.
        return {}
