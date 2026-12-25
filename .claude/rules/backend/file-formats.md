---
paths:
  - "workspace/files/services/{raster_formats,raw_images,jpeg_xl,media_info,ffmpeg,detection,filetype,document_info,text_extraction,ebooks}.py"
  - "workspace/files/services/thumbnails/**"
  - "workspace/photos/services/**"
  - "workspace/mail/services/**"
  - "workspace/common/dav/**"
  - "workspace/common/{svg,svg_draw,qr}.py"
  - "pyproject.toml"
  - "scripts/frontend/package.json"
---

# File formats and protocols

## File formats and protocols - a maintained library, never a hand-written parser

Reading a binary format (image and video containers, EXIF, TIFF directories, JPEG markers, ISO boxes, archives, office documents) or speaking a protocol is a library's job. A parser written for the occasion handles the three sample files it was written against, carries its own denial-of-service holes (an unbounded scan, a whole file read into memory), and has to be written a second time in JS the day the browser needs the same answer. We shipped exactly that for camera RAW photos - TIFF directory walking, CR3 box lookup and JPEG marker scanning, server side and again in the viewer - and replaced all of it with LibRaw (`rawpy` on the server, the vendored `libraw-wasm` in the viewer).

**Rules:**

- Search before writing: PyPI and npm, for a maintained library with wheels for our Python version (3.14) on Linux, macOS and Windows, or a browser build that runs without a CDN. Its licence must fit `project/dependency-licenses.md`. Prefer the established native library's bindings (LibRaw, libheif, ffmpeg, exiv2) over a pure-Python or pure-JS reimplementation.
- Check the candidate on real files before adopting it, not on synthetic bytes: a content-sniffing library that files a NEF under TIFF and a CR3 under audio is not an answer, however clean its API.
- Server-side decoding plugs in where the rest of the code already looks: a Pillow plugin registered in `files/services/raster_formats.py` (`pi-heif-decoder`, `rawpy`), so thumbnails, EXIF and faces need no new branch. A format the browser cannot show gets the vendored library on the image viewer's `<img>` error path, the way `heic-to` and `libraw-wasm` do, never a server-side rendition route.
- When a library covers most of the need, take its output and adapt the last mile (the RAW plugin copies LibRaw's `DateTime` into `DateTimeOriginal`), rather than parsing the file a second time to fill the gap.
- When no library fits, stop and ask before writing a parser. If one is agreed, it caps what it reads (size, iterations), is tested against real files, and exists once - a JS twin of a Python parser is the same mistake twice.
- A test fixture may build a format by hand (a minimal DNG in `files/tests/rasters.py`), provided the real library accepts it: that is the check that the fixture is the format and not an imitation of it.
- Mail follows the same rule for its protocol and its format: IMAP goes through IMAPClient (`mail/services/imap_connection.py`), messages are read and built with the standard library's modern email API (`email.policy.default`), never with raw `imaplib`, `email.mime` or `email.header`. `mail/tests/test_protocol_libraries.py` fails on such an import. A change to the IMAP services is checked against real servers with `mail/tests/test_imap_live.py` (its docstring has the `docker run` line), and a change to message parsing against the corpus in `mail/tests/corpus/`: the unit tests run on an in-memory server (`mail/tests/imap_fake.py`) that only the live suite holds to the protocol.
