"""What tells one drawing of a file's thumbnail from the next.

A thumbnail is cached for a day under its URL. Every write that changes what
it shows - new bytes, a new edit - bumps ``File.thumbnail_revision`` and
leaves the thumbnail pending until it is drawn again, so a URL carrying the
revision is a new URL for every new drawing.
"""


def thumbnail_version(revision):
    """The token a thumbnail URL carries for the drawing of *revision*, empty
    for a thumbnail never drawn again since its file was created."""
    return str(revision) if revision else ""


def versioned_thumbnail_url(url, file_obj):
    """*url*, a thumbnail of *file_obj*, made unique to what it shows."""
    version = thumbnail_version(file_obj.thumbnail_revision)
    if not url or not version:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}v={version}"


def thumbnail_etag(file_obj):
    """The quoted ``ETag`` of the drawing *file_obj*'s thumbnail shows now."""
    return f'"{file_obj.uuid}-t{file_obj.thumbnail_revision}"'
