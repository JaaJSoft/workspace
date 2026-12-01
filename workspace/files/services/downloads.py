"""What a download answers: a redirect to the store when it signs URLs,
an archive written as it is read, an image as its edit shows it."""

from django.http import HttpResponse, HttpResponseRedirect

from workspace.common.http_ranges import safe_filename
from workspace.common.stored_content import is_active_content

from ..metrics import FILES_DOWNLOAD_BYTES
from ..models import File
from .image_edits import render_edited
from .scanning.policy import exclude_blocked


def signed_redirect(request, file_obj, *, attachment):
    """A redirect to *file_obj*'s blob on its store, or None to serve it here.

    The URL carries the content type and the disposition the app would have
    sent. Whoever holds it can fetch the blob until it expires, so only call
    this once access and quarantine have been checked.

    A type a browser would run as a page (HTML, SVG, XML) is always served
    here: the store sends none of the headers that keep it from running.
    """
    if is_active_content(file_obj.mime_type or ""):
        return None
    url = file_obj.content.storage.signed_url(
        file_obj.content.name,
        filename=file_obj.name,
        attachment=attachment,
        content_type=file_obj.mime_type,
    )
    if url is None:
        return None
    response = HttpResponseRedirect(url)
    # The URL expires: a cache must never hand out a stale one.
    response["Cache-Control"] = "private, no-store"
    if file_obj.size and "HTTP_RANGE" not in request.META:
        FILES_DOWNLOAD_BYTES.inc(file_obj.size)
    return response


def _chunks(field_file, block_size=65536):
    """The bytes of *field_file* block by block, its handle closed at the end."""
    handle = field_file.open("rb")
    try:
        while True:
            chunk = handle.read(block_size)
            if not chunk:
                return
            yield chunk
    finally:
        handle.close()


def zip_stream(entries):
    """A ``ZipStream`` of ``(file, name in the archive)`` pairs.

    Written as the response is read, so an archive of any size holds one
    block in memory. A file without a blob is left out.
    """
    from zipstream import ZIP_DEFLATED, ZipStream

    archive = ZipStream(compress_type=ZIP_DEFLATED)
    for file_obj, arcname in entries:
        if not file_obj.content:
            continue
        archive.add(
            _chunks(file_obj.content), arcname=arcname, size=file_obj.size or None
        )
    return archive


def folder_entries(folder, prefix=""):
    """The files below *folder* a download may carry, each with its path
    from the folder, under *prefix*.

    The folder's own tree, not the caller's: a folder reached through a
    group still expands what others added below it.
    """
    below = f"{folder.path}/"
    files = exclude_blocked(
        File.objects.filter(
            folder._descendant_filter(include_self=False),
            node_type=File.NodeType.FILE,
            deleted_at__isnull=True,
        )
        .exclude(content="")
        .exclude(content__isnull=True)
    )
    for file_obj in files:
        yield file_obj, prefix + file_obj.path[len(below) :]


def edited_download_response(file_obj):
    """*file_obj*, rotated and cropped as its edit shows it, as an attachment;
    None when it cannot be rendered, and the caller serves the original."""
    rendered = render_edited(file_obj)
    if rendered is None:
        return None
    data, content_type, name = rendered
    response = HttpResponse(data, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{safe_filename(name)}"'
    response["Cache-Control"] = "private, no-cache"
    FILES_DOWNLOAD_BYTES.inc(len(data))
    return response
