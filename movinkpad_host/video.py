"""Video: a GStreamer child process makes H.264, this module cuts it into pictures.

GStreamer runs as a separate program, so its licences stay out of this code.
The child writes one Annex B byte stream to a pipe. A pipe read is not a
picture, so PictureSplitter finds the picture edges itself.
"""

import asyncio
import collections
import logging
import os
import signal
import subprocess
from dataclasses import dataclass

from .protocol import MAX_VIDEO_PAYLOAD, TABLET_MAX_PICTURE

log = logging.getLogger(__name__)

START_CODE = b"\x00\x00\x00\x01"
SLICE_TYPES = (1, 5)          # non-key and key picture slices
HEADER_TYPES = (6, 7, 8, 9)   # SEI, SPS, PPS, access unit delimiter
ENCODER_ORDER = ("nvcuda", "x264", "openh264")   # hardware first, then the better software encoder
FPS = 30                      # default; the key interval is one second of frames: the tablet has no known way to ask for a key picture
MAX_QUEUE = 4                 # pictures waiting for the socket; more than this and we jump to the next key picture
TEST_SOURCE_SIZE = (1280, 720)
VBV_KBIT = 4000               # rate buffer cap: keeps one key picture near 500 KB, well under the tablet's 1 MiB


class VideoError(Exception):
    """The encoder died or produced bad data."""


@dataclass(frozen=True)
class Picture:
    data: bytes   # Annex B, 4-byte start codes, no delimiter NALs
    key: bool     # holds an IDR slice
    setup: bytes  # SPS and PPS found in this picture, or b""


def _make_picture(nals):
    types = [n[0] & 31 for n in nals]
    setup = b"".join(START_CODE + n for n, t in zip(nals, types) if t in (7, 8))
    return Picture(b"".join(START_CODE + n for n in nals), 5 in types, setup if 7 in types and 8 in types else b"")


class PictureSplitter:
    """Cuts an Annex B stream into pictures, whatever the read sizes or start code length.

    A new picture starts at a delimiter, SPS, PPS or SEI that follows a slice,
    or at a slice whose first_mb_in_slice is 0. Delimiters are dropped.
    A picture is handed out as soon as the first bytes of the next one arrive.
    """

    def __init__(self, max_picture=MAX_VIDEO_PAYLOAD):
        self._buf = bytearray()
        self._nals = []          # finished NALs of the open picture
        self._size = 0
        self._has_slice = False
        self._begun = False      # the NAL at the buffer tail was already checked for a picture edge
        self._max = max_picture

    def feed(self, data):
        self._buf += data
        out = []
        starts = self._start_codes()
        if not starts:
            del self._buf[:-2]   # keep a possible partial start code
            return out
        del self._buf[:starts[0]]
        starts = [s - starts[0] for s in starts]
        for a, b in zip(starts, starts[1:] + [None]):
            if b is None:
                body = self._buf[a + 3:]
                if body and not self._begun and (body[0] & 31 not in SLICE_TYPES or len(body) > 1):
                    self._begun = True
                    self._edge(body[0] & 31, body[1] if len(body) > 1 else 0, out)
                break
            nal = bytes(self._buf[a + 3:b]).rstrip(b"\x00")
            if nal:
                if not self._begun:
                    self._edge(nal[0] & 31, nal[1] if len(nal) > 1 else 0, out)
                self._add(nal)
            self._begun = False
        del self._buf[:starts[-1]]
        if len(self._buf) > self._max:
            raise VideoError("one NAL over %d bytes" % self._max)
        return out

    def _start_codes(self):
        found, i = [], self._buf.find(b"\x00\x00\x01")
        while i >= 0:
            found.append(i)
            i = self._buf.find(b"\x00\x00\x01", i + 3)
        return found

    def _edge(self, nal_type, second_byte, out):
        new = (nal_type in HEADER_TYPES and self._has_slice) or \
              (nal_type in SLICE_TYPES and self._has_slice and second_byte & 0x80)  # first_mb_in_slice == 0
        if new and self._nals:
            out.append(_make_picture(self._nals))
            self._nals, self._size, self._has_slice = [], 0, False

    def _add(self, nal):
        t = nal[0] & 31
        if t == 9:
            return
        self._size += len(nal) + 4
        if self._size > self._max:
            raise VideoError("picture over %d bytes" % self._max)
        self._nals.append(nal)
        if t in SLICE_TYPES:
            self._has_slice = True


# ---- encoder command line ----

def _encoder(name, kbps, fps=FPS):
    if name == "nvcuda":
        return ["nvcudah264enc", "bitrate=%d" % kbps, "gop-size=%d" % fps, "b-frames=0", "preset=p1",
                "tune=ultra-low-latency", "zero-reorder-delay=true", "aud=true", "repeat-sequence-header=true",
                "max-bitrate=%d" % kbps, "vbv-buffer-size=%d" % min(VBV_KBIT, kbps)]
    if name == "openh264":
        return ["openh264enc", "bitrate=%d" % (kbps * 1000), "gop-size=%d" % fps, "usage-type=screen",
                "rate-control=bitrate", "complexity=low", "enable-frame-skip=false"]
    if name == "x264":   # software fallback; needs gstreamer1.0-plugins-ugly
        return ["x264enc", "bitrate=%d" % kbps, "key-int-max=%d" % fps, "bframes=0", "tune=zerolatency",
                "speed-preset=ultrafast", "byte-stream=true", "aud=true",
                "vbv-buf-capacity=%d" % max(1, min(1000, VBV_KBIT * 1000 // kbps))]   # in ms of bitrate
    raise VideoError("unknown encoder %r" % name)


def _encoder_works(name, size):
    """Encode three frames at the real size. The element can exist and still fail to load (driver, GPU) or reject the size."""
    args = (["gst-launch-1.0", "-q", "videotestsrc", "num-buffers=3", "!", "video/x-raw,width=%d,height=%d,framerate=30/1" % size,
             "!", "videoconvert", "!"] + _encoder(name, 1000) + ["!", "fakesink"])
    try:
        return subprocess.run(args, capture_output=True, timeout=15, stdin=subprocess.DEVNULL).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def _element_exists(element):
    try:
        return subprocess.run(["gst-inspect-1.0", "--exists", element], capture_output=True, timeout=15).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def find_encoder(wanted="auto", size=(640, 480)):
    names = ENCODER_ORDER if wanted == "auto" else (wanted,)
    for name in names:
        if _element_exists(_encoder(name, 1)[0]) and _encoder_works(name, size):
            return name
    raise VideoError("no H.264 encoder found (tried %s). Run movinkpad-host --check for the packages your distribution needs" % ", ".join(names))


def pipeline_args(source, canvas, kbps, encoder, pipewire_fd=None, pipewire_node=None, source_size=None, fit="fill", fps=FPS,
                  x11_area=None, cursor="embedded"):
    """gst-launch argument list. fit "fill" stretches the source to the canvas; "letterbox" keeps its shape and adds black bars."""
    w, h = canvas
    if source == "test":
        head = ["videotestsrc", "is-live=true", "pattern=smpte", "!",
                "video/x-raw,width=%d,height=%d,framerate=%d/1" % (*TEST_SOURCE_SIZE, fps)]
    elif source == "portal":
        # keepalive-time repeats the last frame: PipeWire sends nothing while the screen is still
        # do-timestamp (with videorate skip-to-first) stopped a measured 285 pictures/s flood that crashed the tablet over USB
        head = ["pipewiresrc", "fd=%d" % pipewire_fd, "path=%d" % pipewire_node, "always-copy=true", "keepalive-time=100", "do-timestamp=true"]
        if source_size:   # pin the native size, else the source may adopt the canvas size and the compositor scales it for us
            head += ["!", "video/x-raw,width=%d,height=%d" % source_size]
    elif source == "x11":   # X11 sessions: read the screen straight from the X server (ximagesrc, gst-plugins-good)
        x, y, aw, ah = x11_area
        # end corners are inclusive (measured: endx=99 gives 100 pixels); the caps pace the grabs, else it grabs flat out
        head = ["ximagesrc", "use-damage=false", "show-pointer=%s" % ("true" if cursor == "embedded" else "false"),
                "startx=%d" % x, "starty=%d" % y, "endx=%d" % (x + aw - 1), "endy=%d" % (y + ah - 1),
                "!", "video/x-raw,framerate=%d/1" % fps]
    else:
        raise VideoError("unknown source %r" % source)
    return (["gst-launch-1.0", "-q"] + head + [
        "!", "videorate", "skip-to-first=true", "!", "video/x-raw,framerate=%d/1" % fps,
        "!", "videoscale", "add-borders=%s" % ("true" if fit == "letterbox" else "false"), "!", "video/x-raw,width=%d,height=%d,pixel-aspect-ratio=1/1" % (w, h),
        "!", "videoconvert", "!", "queue", "max-size-buffers=2", "leaky=downstream", "!"]
        + _encoder(encoder, kbps, fps) + [
        "!", "video/x-h264,profile=constrained-baseline",
        "!", "h264parse", "config-interval=-1",
        "!", "video/x-h264,stream-format=byte-stream,alignment=au",
        "!", "fdsink", "fd=1"])


class VideoFeed:
    """Runs the encoder and hands out pictures.

    Before streaming starts it only remembers the codec setup (SPS and PPS).
    After begin_streaming() it waits for a key picture, then queues pictures.
    If the socket cannot keep up, it drops the queue and waits for the next key picture.
    """

    def __init__(self, args, pass_fds=()):
        self._args, self._pass_fds = args, tuple(pass_fds)
        self._proc = None
        self._reader = None
        self._queue = collections.deque()
        self._wake = asyncio.Event()
        self._setup = None
        self._streaming = False
        self._need_key = True
        self._error = None
        self.stderr_tail = collections.deque(maxlen=20)

    async def start(self):
        self._proc = await asyncio.create_subprocess_exec(
            *self._args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            pass_fds=self._pass_fds, start_new_session=True)  # own process group so we can stop the whole pipeline
        self._reader = [asyncio.create_task(self._read_stdout()), asyncio.create_task(self._read_stderr())]

    async def _read_stderr(self):
        while chunk := await self._proc.stderr.read(4096):   # chunks, not lines: a huge line must not kill this task
            self.stderr_tail.append(chunk.decode("utf-8", "replace").strip()[-300:])

    async def _read_stdout(self):
        splitter = PictureSplitter()
        try:
            while chunk := await self._proc.stdout.read(65536):
                for pic in splitter.feed(chunk):
                    self._on_picture(pic)
            await self._proc.wait()
            self._error = VideoError("encoder stopped (exit %s): %s" % (self._proc.returncode, " | ".join(self.stderr_tail)))
        except Exception as e:
            self._error = e if isinstance(e, VideoError) else VideoError("video reader failed: %s" % e)
        self._wake.set()

    def _on_picture(self, pic):
        if pic.setup and self._setup is None:
            self._setup = pic.setup
            self._wake.set()
        if not self._streaming:
            return
        if len(pic.data) > TABLET_MAX_PICTURE:   # sending it would make the tablet drop the link
            log.warning("dropped a %d byte picture (tablet limit %d); lower --bitrate if this repeats", len(pic.data), TABLET_MAX_PICTURE)
            self._need_key = True
            return
        if self._need_key and not pic.key:
            return
        self._need_key = False
        self._queue.append(pic)
        if len(self._queue) > MAX_QUEUE:
            log.debug("video queue full, jumping to the next key picture")
            self._queue.clear()
            if pic.key:   # a fresh key picture is the one to keep
                self._queue.append(pic)
            else:
                self._need_key = True
        self._wake.set()

    async def wait_setup(self, timeout):
        """SPS and PPS bytes. Waits until the encoder has produced a first key picture."""
        async with asyncio.timeout(timeout):
            while self._setup is None:
                self._check()
                self._wake.clear()
                await self._wake.wait()
        return self._setup

    def begin_streaming(self):
        self._streaming, self._need_key = True, True
        self._queue.clear()

    async def next(self):
        while not self._queue:
            self._check()
            self._wake.clear()
            await self._wake.wait()
        return self._queue.popleft()

    def _check(self):
        if self._error:
            raise self._error

    async def stop(self):
        proc = self._proc
        if proc is None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)   # sent before the first await, so a second cancel cannot skip it
        except ProcessLookupError:
            pass
        done = False
        try:
            for sig in (signal.SIGTERM, signal.SIGKILL):   # the group, even if gst-launch itself already exited
                try:
                    os.killpg(proc.pid, sig)
                    await asyncio.wait_for(proc.wait(), 2.0)
                    if sig == signal.SIGTERM:
                        await asyncio.sleep(0.2)
                        os.killpg(proc.pid, 0)   # raises if the group is gone
                except ProcessLookupError:
                    break
                except asyncio.TimeoutError:
                    continue
            done = True
        finally:
            if not done:   # cancelled mid-way: make sure nothing of the group survives
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            self._proc = None
            for task in self._reader:
                task.cancel()
            await asyncio.gather(*self._reader, return_exceptions=True)
