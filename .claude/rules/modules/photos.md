---
paths:
  - "workspace/photos/**"
---

# Photos

## Photos - `workspace.photos.queries`

```python
from workspace.photos.queries import (
    ALL, MINE, SHARED, contributable_among, has_shared_photos, hidden_entries, hideable_among,
    library_among, library_files, library_groups, library_hits, library_tags, media_among,
)

files = library_files(user)          # the user's personal analyzed photos and videos, as live File rows
files = library_files(user, SHARED)  # photos other people shared with the user (directly, via a group or a project)
files = library_files(user, ALL)     # every photo the user can open (files.queries.accessible_file_ids)
files = library_files(user, group)   # one group's folder; empty for a group the user is not in
tags = library_tags(user, scope)     # the user's tags carried by a photo in scope, with photo_count
groups = library_groups(user)        # the user's groups whose folder holds a photo
shared = has_shared_photos(user)     # whether the Shared with me tab has anything to show
hits = library_hits(user)            # library_files(user, ALL) for a full-text search (mine=True: the personal ones)
hidden = hidden_entries(user)        # the photos, videos and folders the user hid and can still open, as HiddenFile rows

# A request about the files it names checks those rows alone, never the whole library:
files = library_among(user, uuids)        # library_files(user, ALL) among uuids
media = media_among(user, uuids)          # the same, hidden ones included, each carrying is_hidden
rows = hideable_among(user, uuids)        # the photos they can open and the folders of their own tree, as a list
files = contributable_among(user, uuids)  # what an invited album member may add: their own and their groups'
```

What the user hid from their library is out of every scope unless `hidden=` asks for it: `True` for it alone, `None` along with the rest. `GET /api/v1/photos/media` lists `library_files(user, scope, hidden=None)` with `with_hidden_flag`, where a filter decides (`filters.listed_media`). `library_files(user, ALL)` reads everything the user can open before anything narrows it: a list starts from it, a request naming files asks a `*_among` helper, whose cost is what it names. The scopes start from the `files.queries` helpers and `FileShare.objects.reaching`, so trashed files drop out and come back on restore without touching their `MediaItem` row, and quarantined files are excluded. A raster image or a video without a `MediaItem` row has not been analyzed yet; it is not in the library. `MediaItem.media_type` tells photos and videos apart, and a video container pinned to the audio viewer (a voice recording) is neither.

A `MediaItem` row carries its file's tree (`owner`, `group`), copied for one purpose: an index holding a library and its capture dates together (`media_item_personal_idx`, `media_item_group_idx`), which a page of the timeline is read from in order instead of sorting the library. The copy is written by the analysis, follows a move in `handlers.follow_moved_photo`, and a row out of step is pending again for the hourly catch-up. It is never read for access: `in_capture_order(user, scope, files)` adds the tree on the `MediaItem` side of a queryset that keeps every condition on the files, so a copy a move has not reached yet keeps a photo out of a page and never shows one. Nor is it a reason to delete a row: `owner` is `SET_NULL`, so an account deleted while a late copy still names it leaves the row with its file, without an owner and pending again. Only a whole library goes through it (the two timeline views, `_paged`): narrowed to a few photos (favorites, a tag, a person, the hidden ones), SQLite without statistics walks the index past every other photo where it should start from the filter.

Albums have their own helpers in the same module:

```python
from workspace.photos.queries import album_files, get_album_role, reachable_album, user_albums

albums = user_albums(user)                # personal albums + the user's groups' albums
album = reachable_album(user, album_uuid) # the album or None - 404 on None
role = get_album_role(user, album)        # 'owner' | None
files = album_files(user, album)          # its items the user can open, as live File rows
```

`album_files` is `library_files(user, ALL)` narrowed to the album's items, so an item whose file was trashed, quarantined or stopped being shared with the viewer drops out instead of leaking through the album. Album writes are gated by `AlbumActionRegistry` (`POST /api/v1/photos/albums/available-actions`).
