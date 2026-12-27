"""What the models are sent of an image being edited with a prompt.

Never its raw bytes: image backends decode PNG, JPEG and WebP only, and know
nothing of the rotation and crop kept beside the file. They get the picture
the viewer shows, turned, cropped, in sRGB and no larger than they can use.
"""

import io
import logging
from typing import NamedTuple

from workspace.common.logging import scrub

from .image_edits import DOWNLOAD_MAX_PIXELS, apply_edit, crop_scale
from .raster_formats import RASTER_LABELS

logger = logging.getLogger(__name__)

SVG_LABEL = "svg"
# The longest side of the picture an image model edits, and of the one a
# vision model reads to word the request: both scale down what is larger.
EDIT_SIDE = 2048
VISION_SIDE = 1024


class UnreadablePicture(ValueError):
    """The bytes are no picture this server decodes."""


class PictureTooLarge(ValueError):
    """The picture has more pixels than a request may decode."""


class Picture(NamedTuple):
    """A PNG and the size it shows at."""

    data: bytes
    width: int
    height: int


def can_ai_edit_type(file_type):
    """Whether a file of content label *file_type* can be edited with a prompt."""
    return file_type in RASTER_LABELS or file_type == SVG_LABEL


def _in_srgb(img, icc_profile):
    """*img* as RGB or RGBA in sRGB. The models ignore a colour profile, so a
    phone's wide-gamut photo would come back with its colours washed out."""
    from PIL import ImageCms

    has_alpha = img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info
    mode = "RGBA" if has_alpha else "RGB"
    if icc_profile and img.mode in ("RGB", "RGBA", "CMYK"):
        try:
            return ImageCms.profileToProfile(
                img,
                ImageCms.ImageCmsProfile(io.BytesIO(icc_profile)),
                ImageCms.createProfile("sRGB"),
                outputMode=mode,
            )
        except (ImageCms.PyCMSError, OSError, ValueError) as exc:
            logger.info("Colour profile not applied: %s", scrub(str(exc)))
    return img if img.mode == mode else img.convert(mode)


def _shown(source, *, edit, max_side):
    """The image in the open file *source* as it shows, in sRGB, at most
    *max_side* on a side and without its metadata."""
    from PIL import Image, ImageOps

    try:
        with Image.open(source) as img:
            # Asked before any pixel is read: a JPEG is then decoded at the
            # nearest scale, which is what makes a 48 MP photo cheap.
            side = round(max_side / crop_scale(edit))
            img.draft(None, (side, side))
            if img.width * img.height > DOWNLOAD_MAX_PIXELS:
                raise PictureTooLarge
            icc_profile = img.info.get("icc_profile")
            # Here, or a small picture is left for save() to read off a
            # closed file.
            img.load()
            ImageOps.exif_transpose(img, in_place=True)
            shown = apply_edit(img, edit)
            shown.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            shown = _in_srgb(shown, icc_profile)
    except Image.DecompressionBombError:
        raise PictureTooLarge from None
    except PictureTooLarge:
        raise
    except (OSError, ValueError, SyntaxError, RuntimeError) as exc:
        # RuntimeError: a damaged AVIF.
        raise UnreadablePicture from exc
    # Where a photo was taken is not the provider's business.
    shown.info = {}
    return shown


def _draw(source, *, edit, max_side):
    shown = _shown(source, edit=edit, max_side=max_side)
    buffer = io.BytesIO()
    shown.save(buffer, format="PNG")
    return Picture(buffer.getvalue(), *shown.size)


def compact_picture(data, *, max_side=EDIT_SIDE):
    """``(bytes, mime type)`` of the image in *data*, in any format this server
    decodes: a JPEG, or a PNG when it has transparency to keep."""
    shown = _shown(io.BytesIO(data), edit=None, max_side=max_side)
    buffer = io.BytesIO()
    if shown.mode == "RGBA":
        shown.save(buffer, format="PNG")
        return buffer.getvalue(), "image/png"
    shown.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue(), "image/jpeg"


def uploaded_picture(upload, *, max_side=EDIT_SIDE):
    """The picture in the open file *upload*, for a model."""
    return _draw(upload, edit=None, max_side=max_side)


def stored_picture(file_obj, *, max_side=EDIT_SIDE):
    """*file_obj*'s image as the viewer shows it, for a model.

    A blob that is gone raises the storage's own OSError.
    """
    with file_obj.content.open("rb") as handle:
        if file_obj.type != SVG_LABEL:
            return _draw(handle, edit=file_obj.image_edit, max_side=max_side)
        from workspace.ai.services.vision import seen_image
        from workspace.common.svg import SVG_MIME_TYPE

        drawn = seen_image(handle.read(), SVG_MIME_TYPE)
    if drawn is None:
        raise UnreadablePicture
    return _draw(io.BytesIO(drawn[0]), edit=None, max_side=max_side)
