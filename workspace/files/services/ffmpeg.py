"""Run ffprobe and ffmpeg on the bytes of a stored file.

Both tools need a seekable input: an MP4 whose ``moov`` atom sits at the end
of the file cannot be read from a pipe. The storage hands them a local path:
the blob's own on disk, a temporary copy bounded in size anywhere else.

The binaries are optional. Without them every call raises
:class:`MediaToolError`, and callers degrade: no poster frame, a video with no
metadata.
"""

import json
import shutil
import subprocess
import threading
import time
from contextlib import ExitStack, contextmanager
from fractions import Fraction
from itertools import pairwise

import regex

from workspace.common.storage.backend import BlobTooLarge

# Resolved once, from the deploy's PATH, so a later PATH change cannot
# redirect the subprocess calls. Read through the module (ffmpeg.FFPROBE) so a
# test can patch them away.
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")

PROBE_TIMEOUT = 30
FRAME_TIMEOUT = 60

# A non-local storage backend has to copy the blob to disk before either tool
# can read it; past this size the copy costs more than the result is worth.
MAX_COPY_BYTES = 2 * 1024**3

# The containers ffmpeg may read: those that hold their own picture and sound.
# A manifest (HLS, DASH, concat...) names other files instead, and ffmpeg would
# open them wherever they are on the disk, another user's included.
DEMUXERS = ",".join(
    [
        "mov,mp4,m4a,3gp,3g2,mj2",
        "matroska,webm",
        "avi",
        "mp3",
        "ogg",
        "flac",
        "wav",
        "asf",
        "au",
        "aac",
        "amr",
        "aiff",
        "caf",
    ]
)


class MediaToolError(Exception):
    """ffprobe or ffmpeg is missing, failed, or could not read the input."""


class ReadCutShort(MediaToolError):
    """ffmpeg stopped before the end of a video: it took too long, or failed on
    what came next. *times* are those of the frames already handed over, none
    when it gave no frame at all."""

    def __init__(self, reason, times):
        super().__init__(reason)
        self.times = times


@contextmanager
def local_path(field_file, *, max_bytes=MAX_COPY_BYTES):
    """A filesystem path holding the bytes of *field_file*.

    Raises ``FileNotFoundError`` when the blob is missing from storage, and
    :class:`MediaToolError` when a copy would exceed *max_bytes*.
    """
    with ExitStack() as stack:
        try:
            path = stack.enter_context(
                field_file.storage.local_path(field_file.name, max_bytes=max_bytes)
            )
        except BlobTooLarge as exc:
            raise MediaToolError("the file is too large to copy for reading") from exc
        yield path


def input_args(path):
    """The arguments naming *path* as the input of ffmpeg or ffprobe.

    Every command goes through here: the bytes are an upload's, and ffmpeg
    picks the demuxer from what they say, not from the file's name.
    """
    # The file: prefix and the protocol list keep it off the network.
    return [
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        DEMUXERS,
        "-i",
        f"file:{path}",
    ]


def _output(command, timeout):
    """What *command* prints, its errors left out: a damaged video has ffmpeg
    write a few lines for each packet, hundreds of MB to hold for nothing."""
    return subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=True,
    ).stdout


def probe(path, *, timeout=PROBE_TIMEOUT):
    """ffprobe's report on the container and the streams of the file at *path*."""
    if not FFPROBE:
        raise MediaToolError("ffprobe is not installed")
    command = [
        FFPROBE,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        *input_args(path),
    ]
    try:
        report = json.loads(_output(command, timeout) or b"{}")
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise MediaToolError(str(exc)) from exc
    if not isinstance(report, dict):
        raise MediaToolError("ffprobe returned no report")
    return report


def duration(report):
    """The container duration in seconds from a :func:`probe` report, or None."""
    try:
        value = float(report.get("format", {}).get("duration"))
    except TypeError, ValueError:
        return None
    return value if value > 0 else None


def start_time(report):
    """Seconds before the first frame of a :func:`probe` report, 0 when unknown.

    A player counts from there: the frame at *t* in ffmpeg's clock is shown at
    ``t - start_time``.
    """
    try:
        value = float(report.get("format", {}).get("start_time"))
    except TypeError, ValueError:
        return 0.0
    return value if value > 0 else 0.0


def video_stream(report):
    """The first real video stream of a :func:`probe` report, or ``{}``.

    An embedded cover picture (an album art, a thumbnail track) is reported
    as a video stream too, and is not one.
    """
    for stream in _streams(report):
        if stream.get("codec_type") != "video":
            continue
        if (stream.get("disposition") or {}).get("attached_pic"):
            continue
        return stream
    return {}


def display_size(report):
    """(width, height) of the video of a :func:`probe` report as a player
    shows it, the rotation the container carries applied; None when unknown.
    """
    stream = video_stream(report)
    width, height = _positive(stream.get("width")), _positive(stream.get("height"))
    if not width or not height:
        return None
    if _rotation(stream) % 180 == 90:
        return height, width
    return width, height


def fit(size, max_side):
    """*size* shrunk to *max_side* on its longest side, never enlarged."""
    width, height = size
    scale = min(1.0, max_side / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def _positive(value):
    return value if isinstance(value, int) and value > 0 else None


def _rotation(stream):
    """The rotation a player applies, in degrees, from the display matrix
    (current ffmpeg) or the ``rotate`` tag (older muxers)."""
    for side_data in stream.get("side_data_list") or []:
        if isinstance(side_data, dict) and "rotation" in side_data:
            return _degrees(side_data["rotation"])
    tags = stream.get("tags")
    if not isinstance(tags, dict):
        return 0
    return _degrees({str(k).lower(): v for k, v in tags.items()}.get("rotate"))


def _degrees(value):
    try:
        return round(float(value)) % 360
    except TypeError, ValueError:
        return 0


def audio_stream(report):
    """The first audio stream of a :func:`probe` report, or ``{}``."""
    for stream in _streams(report):
        if stream.get("codec_type") == "audio":
            return stream
    return {}


def _streams(report):
    return [s for s in report.get("streams") or [] if isinstance(s, dict)]


def extract_frame(path, *, at, max_size, timeout=FRAME_TIMEOUT):
    """One frame of the video at *path*, *at* seconds in, as PNG bytes.

    The frame is displayed the way a player shows it (ffmpeg applies the
    rotation the container carries) and fits within *max_size*. Empty bytes
    mean there was no frame at that point, typically a seek past the end.
    """
    if not FFMPEG:
        raise MediaToolError("ffmpeg is not installed")
    width, height = max_size
    command = [
        FFMPEG,
        "-nostdin",
        "-v",
        "error",
        # Before -i, the seek jumps to the nearest keyframe instead of
        # decoding everything up to it.
        "-ss",
        f"{max(at, 0):.3f}",
        *input_args(path),
        "-frames:v",
        "1",
        "-vf",
        # Shrinks to fit, never enlarges: min() keeps a small video its size.
        f"scale=w='min({width},iw)':h='min({height},ih)'"
        ":force_original_aspect_ratio=decrease",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "pipe:1",
    ]
    try:
        return _output(command, timeout)
    except (subprocess.SubprocessError, OSError) as exc:
        raise MediaToolError(str(exc)) from exc


# The unit types, in a codec's stream, of the pictures that decode without any
# other. The container's own keyframe flag says less: in H.264 it also marks
# where an open GOP or an intra refresh starts, which a decoder asked for the
# keyframes alone may leave out.
_STANDALONE_UNITS = {"h264": "5", "hevc": "16-21"}

# A video can hold millions of pictures of a few bytes: their times would fill
# the memory. This many is one a second for a day.
_MAX_KEYFRAMES = 100_000


def keyframe_times(path, report, *, limit=_MAX_KEYFRAMES, timeout=PROBE_TIMEOUT):
    """When the pictures of the video at *path* that decode without any other
    are shown, in ffmpeg's clock (see :func:`sample_frames`), in order. The
    first *limit* of them.

    Empty for a codec they are not told apart in, or when they cannot be
    listed. The file is read, nothing is decoded.
    """
    units = _STANDALONE_UNITS.get(video_stream(report).get("codec_name"))
    if units is None or not FFMPEG:
        return []
    command = [
        FFMPEG,
        "-nostdin",
        "-v",
        "error",
        *input_args(path),
        "-an",
        "-sn",
        "-dn",
        "-c",
        "copy",
        "-bsf:v",
        f"filter_units=pass_types={units}",
        "-frames:v",
        str(limit),
        "-f",
        "framecrc",
        "pipe:1",
    ]
    try:
        return _packet_times(_output(command, timeout).decode("ascii"))
    except subprocess.SubprocessError, OSError, ValueError, IndexError:
        return []


def _packet_times(listing):
    """The time of each packet of a framecrc *listing*, in order.

    The line ``#tb 0: 1/19200`` gives the unit of the times, and a packet reads
    ``stream, dts, pts, duration, size, checksum``. One before zero is left
    out: a trimmed video keeps the pictures its first one is decoded from, and
    no player shows them.
    """
    unit, times = Fraction(0), []
    for line in listing.splitlines():
        if line.startswith("#tb"):
            unit = Fraction(line.partition(":")[2].strip())
        elif not line.startswith("#"):
            times.append(float(int(line.split(",")[2]) * unit))
    return sorted(at for at in times if at >= 0)


# How much longer than the pace asked for the video may go without a keyframe:
# one every 30 frames, at 29.97 a second, is one every 1.001 s.
_KEYFRAME_TOLERANCE = 1.05
# Seconds between two keyframes, on average, below which the pictures between
# them are too few to be worth leaving out. Some cameras write nothing else.
_KEYFRAME_MIN_SPACING = 0.25


def _keyframe_slack(path, report, interval, timeout):
    """How early or late a frame may be taken, in seconds, for the video at
    *path* to be read from its keyframes alone at a pace of *interval*.

    None when it has to be decoded whole: its keyframes are too far apart, too
    close together, or unknown. And when it has only one, a clip too short for
    the pace to tell: every change of scene in it would go unseen.
    """
    length = duration(report)
    if length is None:
        return None
    most = int(min(length / _KEYFRAME_MIN_SPACING, _MAX_KEYFRAMES))
    times = keyframe_times(path, report, limit=most + 1, timeout=timeout)
    if not 2 <= len(times) <= most:
        return None
    # Nothing stands before the first one: the frame due at the start waits for
    # it, twice as late as between two keyframes.
    stretches = pairwise([-times[0], *times, length])
    longest = max(after - before for before, after in stretches)
    return longest / 2 if longest <= interval * _KEYFRAME_TOLERANCE else None


def _selection(interval, slack, scene, scene_gap):
    """The expression by which ffmpeg's ``select`` filter takes a frame.

    Its register 0 holds when the next one is due. A frame taken within *slack*
    of that leaves the due times after it where they were, so that keyframes
    met early or late do not change how many are taken.
    """
    restart = "isnan(prev_selected_t)"
    if scene is not None:
        # The scene score compares every decoded frame with the one before:
        # only asked for when wanted.
        restart += f"+gt(scene,{scene})*gte(t-prev_selected_t,{scene_gap:.3f})"
    return (
        f"if({restart},st(0,t+{interval:.3f}),"
        f"if(gte(t,ld(0)-{slack:.3f}),"
        f"st(0,max(ld(0),t-{slack:.3f})+{interval:.3f})))"
    )


_PTS_TIME = regex.compile(rb"\bpts_time:\s*(-?[0-9.]+)")


def sample_frames(
    path,
    report,
    on_frame,
    *,
    size,
    interval,
    max_frames,
    scene=None,
    scene_gap=0.5,
    timeout=FRAME_TIMEOUT,
):
    """Hand frames of the video at *path* to *on_frame*; return their times.

    *report* is what :func:`probe` says of the video. A frame is taken at the
    start, then whenever *interval* seconds have passed since the last one
    taken. With *scene*, one is also taken at every scene change (ffmpeg's
    scene score above *scene*) at least *scene_gap* seconds after the last one.
    At most *max_frames* are taken, from the start: the budget runs out before
    the end of a video with more scene changes than it allows.

    A video that has a keyframe at least every *interval* seconds is read from
    those alone, a few pictures to decode where it holds hundreds. Frames are
    taken at the same pace, each within half the time between two keyframes of
    when it was due. A scene change is seen at the first keyframe after it, and
    what comes after the last keyframe is not.

    *on_frame* receives ``(index, pixels)``: RGB24 bytes of exactly *size*
    (width, height, see :func:`display_size` and :func:`fit`), displayed the
    way a player shows them. The returned list
    holds the time of each frame in ffmpeg's clock, in index order; it is only
    known once the video has been read, the frames stream while it decodes so
    that one of them at a time is held in memory. A video that cannot be read
    to its end raises :class:`ReadCutShort`, with the times known so far.
    """
    if not FFMPEG:
        raise MediaToolError("ffmpeg is not installed")
    width, height = size
    deadline = time.monotonic() + timeout
    decoder = []
    # A file can be made to take long to list: what is left of the time has to
    # be enough to decode it.
    slack = _keyframe_slack(path, report, interval, timeout / 4)
    if slack is not None:
        # Not `-discard nokey`, which has an MP4 read by its index and spares
        # the rest of the file: ffmpeg then gives a keyframe the time of
        # another picture, a few frames away.
        decoder += ["-skip_frame", "nokey"]
        # A decoder holds a few pictures per thread and starts one per core:
        # hundreds of MB at 4K, for a handful of pictures one thread reads fast.
        decoder += ["-threads", "1"]
    selection = _selection(interval, slack or 0, scene, scene_gap)
    command = [
        FFMPEG,
        "-nostdin",
        "-hide_banner",
        "-nostats",
        # showinfo reports each frame's time at the info level.
        "-v",
        "info",
        *decoder,
        *input_args(path),
        "-an",
        "-sn",
        "-dn",
        "-vf",
        f"select='{selection}',scale={width}:{height},showinfo",
        "-fps_mode",
        "vfr",
        "-frames:v",
        str(max_frames),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "pipe:1",
    ]
    frame_bytes = width * height * 3
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise MediaToolError(str(exc)) from exc
    times, tail = [], []
    # stderr is read on the side: a pipe left full would stall ffmpeg before
    # its next frame reached stdout.
    reader = threading.Thread(
        target=_read_log, args=(process.stderr, times, tail), daemon=True
    )
    reader.start()
    expired = threading.Event()

    def expire():
        expired.set()
        process.kill()

    timer = threading.Timer(deadline - time.monotonic(), expire)
    timer.start()
    index = 0
    finished = False
    try:
        while not expired.is_set():
            pixels = process.stdout.read(frame_bytes)
            if len(pixels) < frame_bytes:
                break
            on_frame(index, pixels)
            index += 1
        finished = True
    finally:
        timer.cancel()
        if not finished and process.poll() is None:
            process.kill()
        # Closed before waiting: whatever still writes to the pipe (the real
        # ffmpeg behind a wrapper script that was killed) gets a broken pipe
        # instead of blocking on it forever.
        process.stdout.close()
        returncode = process.wait()
        reader.join()
    if expired.is_set():
        raise ReadCutShort(
            f"reading the video took more than {timeout} s", times[:index]
        )
    if returncode != 0:
        raise ReadCutShort(
            b"\n".join(tail).decode(errors="replace") or "ffmpeg failed",
            times[:index],
        )
    return times[:index]


def _read_log(stream, times, tail):
    for line in stream:
        if b"Parsed_showinfo" in line:
            match = _PTS_TIME.search(line)
            if match is not None:
                times.append(float(match[1]))
            continue
        tail.append(line.rstrip())
        del tail[:-5]
    stream.close()
