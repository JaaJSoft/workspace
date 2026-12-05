"""JPEG XL photos, decoded by libjxl through imagecodecs.

Pillow has no JPEG XL support of its own: the opener below teaches it the
format, so thumbnails, EXIF, faces and avatars read it like any other image.

libjxl applies the codestream's orientation while decoding, so the pixels come
out upright and the EXIF orientation is dropped: ``ImageOps.exif_transpose``
would otherwise turn them a second time.
"""

from PIL import ExifTags, Image, ImageFile

# libjxl decodes from memory: past this, a file is not read at all.
MAX_JXL_SIZE = 256 * 1024 * 1024
# An EXIF block weighs a few kilobytes, and a JPEG caps it at 64 KiB.
MAX_EXIF_SIZE = 1024 * 1024

_CONTAINER_SIGNATURE = b"\x00\x00\x00\x0cJXL \r\n\x87\n"
_EXIF_HEADER = b"Exif\x00\x00"
_MODES = {1: "L", 2: "LA", 3: "RGB", 4: "RGBA"}


def _imagecodecs():
    # Imported on first use: it pulls in numpy, which the detection helpers
    # importing this module would otherwise carry into every process.
    import imagecodecs

    return imagecodecs


def is_jpeg_xl(head):
    """Whether *head*, the first bytes of a file, opens a JPEG XL codestream
    or container: libjxl's own signature check."""
    return _imagecodecs().jpegxl_check(bytes(head)) is True


def _boxes(data):
    """``(type, payload)`` of each top-level box of the container in *data*,
    a memoryview: a 32-bit size, a 64-bit one when it reads 1, the rest of the
    file when it reads 0 (ISO/IEC 18181-2)."""
    position = 0
    while position + 8 <= len(data):
        size = int.from_bytes(data[position : position + 4], "big")
        box_type = bytes(data[position + 4 : position + 8])
        header = 8
        if size == 1:
            size = int.from_bytes(data[position + 8 : position + 16], "big")
            header = 16
        elif size == 0:
            size = len(data) - position
        if size < header:
            return
        yield box_type, data[position + header : position + size]
        position += size


def exif_block(data):
    """The EXIF block of the JPEG XL in *data*, ``Exif\\0\\0`` and all, or None.

    The one thing read off the container by hand: imagecodecs exposes no
    metadata box, and libjxl writes the Exif box Brotli-compressed, in a
    ``brob`` box naming the type it wraps, unless told otherwise. A bare
    codestream carries no metadata.
    """
    if not data.startswith(_CONTAINER_SIGNATURE):
        return None
    codecs = _imagecodecs()
    for box_type, payload in _boxes(memoryview(data)):
        if box_type == b"brob" and payload[:4] == b"Exif":
            try:
                payload = memoryview(
                    codecs.brotli_decode(payload[4:], out=MAX_EXIF_SIZE)
                )
            except codecs.BrotliError:
                return None
            box_type = b"Exif"
        if box_type != b"Exif":
            continue
        # A 32-bit offset to the TIFF header opens the box.
        block = bytes(payload[4 + int.from_bytes(payload[:4], "big") :])
        if not block:
            return None
        return block if block.startswith(_EXIF_HEADER) else _EXIF_HEADER + block
    return None


def _eight_bits(pixels):
    """*pixels* as 8-bit samples: what thumbnails, faces and the viewer read."""
    if pixels.dtype.kind == "f":
        return (pixels.clip(0, 1) * 255 + 0.5).astype("uint8")
    if pixels.itemsize > 1:
        return (pixels >> (8 * pixels.itemsize - 8)).astype("uint8")
    return pixels


class JpegXlImageFile(ImageFile.ImageFile):
    """A JPEG XL image, its first frame when it is animated.

    Opening reads the header and the EXIF box; the pixels are decoded on
    load(), so reading a photo's metadata decodes nothing.
    """

    format = "JXL"
    format_description = "JPEG XL"

    def _open(self):
        data = self.fp.read(MAX_JXL_SIZE + 1)
        if len(data) > MAX_JXL_SIZE:
            msg = "JPEG XL too large to open"
            raise SyntaxError(msg)
        codecs = _imagecodecs()
        try:
            info = codecs.jpegxl_info(data)
        except (RuntimeError, ValueError, codecs.JpegxlError) as exc:
            raise SyntaxError(str(exc)) from exc
        # An animation stacks its frames along a leading axis.
        shape = info["shape"][1:] if info["frames"] > 1 else info["shape"]
        channels = shape[2] if len(shape) == 3 else 1
        if info["planar"] or len(shape) not in (2, 3) or channels not in _MODES:
            msg = "unsupported JPEG XL channel layout"
            raise SyntaxError(msg)

        self._mode = _MODES[channels]
        self._size = (shape[1], shape[0])
        if info["iccprofile"]:
            self.info["icc_profile"] = info["iccprofile"]
        exif = exif_block(data)
        if exif:
            self.info["exif"] = exif
        self.tile = [ImageFile._Tile("JXL", (0, 0, *self.size), 0, (data,))]

    def getexif(self):
        exif = super().getexif()
        exif.pop(ExifTags.Base.Orientation, None)
        return exif


class _JpegXlDecoder(ImageFile.PyDecoder):
    # Handed the whole file by _open, through the tile: the stream is not
    # read a second time.
    _pulls_fd = True

    def decode(self, buffer):
        (data,) = self.args
        codecs = _imagecodecs()
        try:
            pixels = codecs.jpegxl_decode(data, index=0)
        except (RuntimeError, ValueError, codecs.JpegxlError) as exc:
            raise OSError(str(exc)) from exc
        self.set_as_raw(_eight_bits(pixels).tobytes())
        return -1, 0


class NotTranscodable(Exception):
    """libjxl cannot carry this JPEG over without losing anything."""


def transcode_jpeg(data):
    """The JPEG XL holding the JPEG in *data* without any loss.

    It keeps the DCT coefficients and what rebuilds the original file byte for
    byte, its EXIF box included. The rebuild is checked before the result is
    handed back: a JPEG XL that would not give the JPEG back is refused.
    """
    codecs = _imagecodecs()
    try:
        # The container carries the EXIF box; a bare codestream would not.
        converted = codecs.jpegxl_encode_jpeg(data, usecontainer=True)
        rebuilt = codecs.jpegxl_decode_jpeg(converted)
    except (RuntimeError, ValueError, codecs.JpegxlError) as exc:
        raise NotTranscodable(str(exc)) from exc
    if rebuilt != data:
        msg = "the JPEG XL does not rebuild the JPEG"
        raise NotTranscodable(msg)
    return converted


def register_jpeg_xl_opener():
    """Teach Pillow JPEG XL; safe to call more than once."""
    Image.register_open(JpegXlImageFile.format, JpegXlImageFile, is_jpeg_xl)
    Image.register_decoder(JpegXlImageFile.format, _JpegXlDecoder)
