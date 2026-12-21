from urllib.parse import urlencode

from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import dateformat
from django.utils.translation import gettext as _

from workspace.common.datetimes import localdate_or_utc
from workspace.common.search import apply_fulltext
from workspace.common.text import fold_text
from workspace.core.module_registry import SearchResult, SearchScope, SearchTag
from workspace.files.services.search_index import FILES_FTS, match_type_for
from workspace.photos.models import MediaItem, PhotoEmbedding
from workspace.photos.queries import (
    ALL,
    MINE,
    library_files,
    library_hits,
    named_face_clusters,
    user_albums,
)
from workspace.photos.services.embedding.registry import embeddings_available
from workspace.photos.services.face_people import person_cards
from workspace.photos.services.photo_embeddings import MAX_QUERY_LENGTH
from workspace.photos.services.timeline import UNDATED
from workspace.users.services.settings import get_user_timezone


def search_photos(query, user, limit, scope=SearchScope.ALL):
    """People named in the photos, albums whose title matches, then photos
    and videos whose name does, then the way to the photos the query
    describes.

    People and albums come first: a name or a title is something the user
    wrote to find the photos again, and there are few of them. People are
    only ever in the user's own photos, so *scope* leaves them alone.
    """
    mine = scope == SearchScope.MINE
    people = search_people(query, user, limit)
    albums = search_albums(query, user, limit - len(people), mine=mine)
    media = _search_media(query, user, limit - len(people) - len(albums), mine=mine)
    found = people + albums + media
    return found + search_by_description_entry(
        query, user, limit - len(found), scope=scope
    )


def search_by_description_entry(query, user, limit, scope=SearchScope.ALL):
    """One result opening the photos *query* describes, ranked by what they
    show (``/photos?q=``) in the library *scope* stands for, where the
    instance embeds photos and that library holds some embedded.

    Nothing is embedded here: the global search runs on every keystroke, and
    the ranking only runs once the user opens it.
    """
    text = " ".join((query or "").split())[:MAX_QUERY_LENGTH]
    if limit <= 0 or not text or not embeddings_available():
        return []
    library = MINE if scope == SearchScope.MINE else ALL
    # By file, not by owner: an embedding belongs to the file's owner, who for
    # a group photo is whoever added it.
    if not PhotoEmbedding.objects.filter(
        file__in=library_files(user, library), embedding__isnull=False
    ).exists():
        return []
    return [
        SearchResult(
            uuid=f"photos-description:{text}",
            name=_("Photos showing “%(text)s”") % {"text": text},
            url=f"{reverse('photos_ui:index')}?{urlencode({'q': text, 'scope': library})}",
            matched_value=text,
            match_type="content",
            type_icon="scan-search",
            module_slug="photos",
        )
    ]


def search_people(query, user, limit):
    """The people named in the user's photos whose name holds *query*, each
    opening their photos. The contacts themselves are People's to find."""
    needle = fold_text((query or "").strip())
    if limit <= 0 or not needle:
        return []
    clusters = (
        named_face_clusters(user)
        .filter(person__search_text__contains=needle, photo_count__gt=0)
        .select_related("person")
    )
    return [
        SearchResult(
            uuid=str(card.person.pk),
            name=card.person.display_name,
            url=f"{reverse('photos_ui:index')}?{urlencode({'person': card.person.pk})}",
            matched_value=card.person.display_name,
            match_type="name",
            type_icon="scan-face",
            module_slug="photos",
            tags=(SearchTag(_("Person"), "info"),),
        )
        for card in person_cards(clusters)[:limit]
    ]


def search_albums(query, user, limit, *, mine=False):
    """The albums the user can open whose title holds *query*, each opening
    the album. *mine* keeps their personal ones, without their groups' nor
    those shared with them."""
    if limit <= 0 or not (query or "").strip():
        return []
    albums = user_albums(user).filter(title__ficontains=query.strip())
    if mine:
        albums = albums.filter(owner=user, group__isnull=True)
    return [
        SearchResult(
            uuid=str(album.uuid),
            name=album.title,
            url=reverse("photos_ui:album", args=[album.uuid]),
            matched_value=album.title,
            match_type="name",
            type_icon="book-image",
            module_slug="photos",
            tags=(SearchTag(_("Album"), "success"),),
        )
        for album in albums.order_by(Lower("title"), "uuid")[:limit]
    ]


def _search_media(query, user, limit, *, mine=False):
    """Photos and videos the user can open whose name matches, each opening
    the timeline on its day.

    The hit lands on the day the photo or video was taken (``?date=``) with
    it open in the viewer (``?open=``), so the result shows it among the ones
    taken around it rather than in whichever folder it was filed. A file
    outside the user's own files opens in the All library, the one that holds
    it whatever the reason the user can see it.
    """
    if limit <= 0:
        return []
    tz = get_user_timezone(user)
    group_ids = set(user.groups.values_list("pk", flat=True))
    qs = apply_fulltext(
        library_hits(user, mine=mine)
        .select_related("media_item")
        .prefetch_related("parent"),
        query,
        index=FILES_FTS,
    ).order_by("-search_rank", "-updated_at")[:limit]

    results = []
    for f in qs:
        taken_at = f.media_item.taken_at
        day = localdate_or_utc(taken_at, tz) if taken_at else None
        params = {"date": day.isoformat() if day else UNDATED, "open": f.uuid}
        personal = f.owner_id == user.pk and f.group_id is None
        if not personal:
            params = {"scope": ALL} | params
        # A file shared on its own says nothing about the folder around it,
        # which belongs to someone else.
        reachable_parent = personal or f.group_id in group_ids
        results.append(
            SearchResult(
                uuid=str(f.uuid),
                name=f.name,
                url=f"/photos?{urlencode(params)}",
                matched_value=f.name,
                match_type=match_type_for(f.name, query),
                type_icon=(
                    "video"
                    if f.media_item.media_type == MediaItem.MediaType.VIDEO
                    else "image"
                ),
                module_slug="photos",
                date=dateformat.format(day, "j M Y") if day else None,
                tags=(
                    (SearchTag(f.parent.name, "success"),)
                    if f.parent and reachable_parent
                    else ()
                ),
            )
        )
    return results
