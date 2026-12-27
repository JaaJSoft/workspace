"""Retype the Markdown files that were given the type of what they quote.

A short ``.md`` holding nothing but a link, a line of HTML or a code block was
stored as json, html or even snap, an archive, which left it out of the notes
and its links unread. Text stored under a ``.md`` or ``.markdown`` name becomes
Markdown: a row filed under code or text is, and the bytes of any other are
read. Binary content keeps its type.

The catch-up reads the links of the retyped notes at its next pass: they have
no ``FileLinkState`` row yet.
"""

import codecs
import logging

from django.db import migrations
from django.db.models import Q

from workspace.common.logging import scrub

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 64 * 1024
_TEXT_CATEGORIES = ("code", "text")
_MARKDOWN = {"type": "markdown", "category": "text", "mime_type": "text/markdown"}


def _is_utf8_text(content):
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        with content.open("rb") as handle:
            while chunk := handle.read(_CHUNK_SIZE):
                if b"\0" in chunk:
                    return False
                decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    except OSError as exc:
        logger.warning("Cannot read %s to retype it: %s", scrub(content.name), exc)
        return False
    return True


def retype_markdown(apps, schema_editor):
    File = apps.get_model("files", "File")
    db = schema_editor.connection.alias

    misread = (
        File.objects.using(db)
        .filter(
            Q(name__iendswith=".md") | Q(name__iendswith=".markdown"),
            node_type="file",
        )
        .exclude(type="markdown")
    )
    misread.filter(category__in=_TEXT_CATEGORIES).update(**_MARKDOWN)
    unsure = misread.exclude(content="").exclude(content__isnull=True)
    for row in list(unsure.only("pk", "content")):
        if _is_utf8_text(row.content):
            File.objects.using(db).filter(pk=row.pk).update(**_MARKDOWN)


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0090_unique_group_root_names"),
    ]

    operations = [
        migrations.RunPython(retype_markdown, migrations.RunPython.noop),
    ]
