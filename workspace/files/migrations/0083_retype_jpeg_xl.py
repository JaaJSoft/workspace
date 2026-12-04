"""Retype the JPEG XL images content detection did not recognize.

Magika's model never predicts its jxl label: it read a bare codestream as
unknown and a container as an ACE archive, so a .jxl was an opaque file with
no thumbnail, left out of the photos library. A row is retyped when its name
carries the .jxl extension and libjxl recognizes the signature of its bytes,
so another file renamed .jxl keeps its type.

The failure ledger goes too, so the thumbnail and photos catch-ups read the
image at their next pass.
"""

import logging

import imagecodecs
from django.db import migrations

from workspace.common.logging import scrub

logger = logging.getLogger(__name__)

_HEAD_SIZE = 64


def retype_jpeg_xl(apps, schema_editor):
    File = apps.get_model("files", "File")
    ProcessingFailure = apps.get_model("files", "ProcessingFailure")
    db = schema_editor.connection.alias

    candidates = (
        File.objects.using(db)
        .filter(name__iregex=r"\.jxl$")
        .exclude(type="jxl")
        .exclude(content="")
        .exclude(content__isnull=True)
    )
    for row in candidates.iterator():
        try:
            with row.content.open("rb") as handle:
                head = handle.read(_HEAD_SIZE)
        except OSError as exc:
            logger.warning(
                "Cannot read %s to retype it: %s", scrub(row.content.name), exc
            )
            continue
        if imagecodecs.jpegxl_check(head) is not True:
            continue
        File.objects.using(db).filter(pk=row.pk).update(
            type="jxl",
            category="image",
            mime_type="image/jxl",
            viewer="",
            has_thumbnail=False,
        )
        ProcessingFailure.objects.using(db).filter(file_id=row.pk).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("files", "0082_file_sort_name"),
    ]

    operations = [
        migrations.RunPython(retype_jpeg_xl, migrations.RunPython.noop),
    ]
