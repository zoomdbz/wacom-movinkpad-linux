import asyncio
import os
import shutil
import unittest

from movinkpad_host.video import ENCODER_ORDER, PictureSplitter, VideoError, VideoFeed, find_encoder, pipeline_args

SC4, SC3 = b"\x00\x00\x00\x01", b"\x00\x00\x01"


def nal(t, first_mb0=True, size=6):
    """A fake NAL: header byte, then a second byte whose top bit is first_mb_in_slice == 0, then filler."""
    return bytes([0x60 | t, 0x88 if first_mb0 else 0x08]) + b"\xaa" * size


AUD, SPS, PPS, SEI = nal(9), nal(7), nal(8), nal(6)
IDR, P1, P2 = nal(5), nal(1), nal(1)
SLICE2 = nal(1, first_mb0=False)   # second slice of the same picture


def split(stream, chunk):
    s, out = PictureSplitter(), []
    for i in range(0, len(stream), chunk):
        out += s.feed(stream[i:i + chunk])
    return out


def annexb(nals, code=SC4):
    return b"".join(code + n for n in nals)


class Splitter(unittest.TestCase):
    def check(self, stream, expected_types):
        """Whatever the read size, the same pictures come out (the last one waits for the next picture to start)."""
        stream += SC4 + AUD   # closes the last picture
        for chunk in (1, 2, 3, 7, 64, 100000):
            pics = split(stream, chunk)
            got = [[n[0] & 31 for n in _nals(p.data)] for p in pics]
            self.assertEqual(got, expected_types, "chunk %d" % chunk)
        return split(stream, 100000)

    def test_with_delimiters(self):
        pics = self.check(annexb([AUD, SPS, PPS, IDR, AUD, P1, AUD, P2]), [[7, 8, 5], [1], [1]])
        self.assertTrue(pics[0].key and not pics[1].key)
        self.assertEqual(pics[0].setup, SC4 + SPS + SC4 + PPS)
        self.assertEqual(pics[1].setup, b"")

    def test_without_delimiters_and_with_three_byte_start_codes(self):
        self.check(annexb([SPS, PPS, IDR, P1, P2], SC3), [[7, 8, 5], [1], [1]])

    def test_sei_and_second_slice_stay_in_their_picture(self):
        self.check(annexb([SPS, PPS, IDR, SEI, P1, SLICE2, SEI, P2]), [[7, 8, 5], [6, 1, 1], [6, 1]])

    def test_oversize_picture_is_an_error(self):
        with self.assertRaises(VideoError):
            PictureSplitter(max_picture=50).feed(annexb([AUD, SPS, PPS, nal(5, size=100), P1]))


@unittest.skipUnless(os.path.exists(os.path.join(os.path.dirname(__file__), "..", "tools", "vid", "test.h264")), "run tools/make_test_stream.sh first")
class RealStream(unittest.TestCase):
    def test_real_encoder_output_splits_into_one_picture_per_frame(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "tools", "vid", "test.h264"), "rb") as f:
            data = f.read()
        aud_count = data.count(SC4 + b"\x09")
        pics = split(data, 4096)
        self.assertEqual(len(pics), aud_count - 1)   # the last picture waits for a next one
        self.assertTrue(pics[0].key and pics[0].setup)
        self.assertTrue(all(p.data.startswith(SC4) and b"\x00\x00\x00\x01\x09" not in p.data for p in pics))


def _encoders():
    found = []
    for name in ENCODER_ORDER:
        try:
            if shutil.which("gst-launch-1.0"):
                found.append(find_encoder(name))
        except VideoError:
            pass
    return found


def _encoder_or_none():
    return (_encoders() or [None])[0]


@unittest.skipUnless(_encoders(), "needs gst-launch-1.0 and an H.264 encoder")
class LiveEncoder(unittest.IsolatedAsyncioTestCase):
    async def test_every_installed_encoder_gives_setup_then_key_pictures(self):
        for name in _encoders():
            with self.subTest(encoder=name):
                await self._check(name)

    async def _check(self, name):
        feed = VideoFeed(pipeline_args("test", (2200, 1440), 4000, name))
        await feed.start()
        try:
            setup = await feed.wait_setup(10)
            self.assertTrue(setup.startswith(b"\x00\x00\x00\x01") and setup.count(b"\x00\x00\x00\x01") == 2)
            feed.begin_streaming()
            pics = [await asyncio.wait_for(feed.next(), 5) for _ in range(40)]
            self.assertTrue(pics[0].key)                       # streaming always starts on a key picture
            self.assertTrue(any(p.key for p in pics[1:]))      # and a new one comes within about a second
        finally:
            await feed.stop()
        self.assertIsNone(feed._proc)


class QueuePolicy(unittest.IsolatedAsyncioTestCase):
    async def test_picture_over_the_tablet_limit_is_dropped(self):
        from movinkpad_host.video import Picture, TABLET_MAX_PICTURE
        feed = VideoFeed(["true"])
        feed.begin_streaming()
        feed._on_picture(Picture(b"x" * (TABLET_MAX_PICTURE + 1), True, b""))
        self.assertEqual(len(feed._queue), 0)
        feed._on_picture(Picture(b"p", False, b""))      # still waiting for a key picture
        self.assertEqual(len(feed._queue), 0)
        feed._on_picture(Picture(b"k", True, b""))
        self.assertEqual([p.data for p in feed._queue], [b"k"])

    async def test_overflow_keeps_an_arriving_key_picture(self):
        from movinkpad_host.video import MAX_QUEUE, Picture
        feed = VideoFeed(["true"])
        feed.begin_streaming()
        feed._on_picture(Picture(b"k", True, b""))
        for _ in range(MAX_QUEUE - 1):
            feed._on_picture(Picture(b"p", False, b""))
        feed._on_picture(Picture(b"K", True, b""))     # one too many, and it is a key picture
        self.assertEqual([p.data for p in feed._queue], [b"K"])


class Pipeline(unittest.TestCase):
    def test_test_source_command_has_no_shell_and_ends_in_a_pipe(self):
        args = pipeline_args("test", (2200, 1440), 12000, "nvcuda")
        self.assertEqual(args[0], "gst-launch-1.0")
        self.assertEqual(args[-2:], ["fdsink", "fd=1"])
        self.assertIn("video/x-raw,width=2200,height=1440,pixel-aspect-ratio=1/1", args)
        self.assertIn("add-borders=false", args)   # default fit is fill
        self.assertIn("add-borders=true", pipeline_args("test", (2200, 1440), 12000, "nvcuda", fit="letterbox"))
        fast = pipeline_args("test", (2200, 1440), 12000, "nvcuda", fps=60)
        self.assertIn("video/x-raw,framerate=60/1", fast)
        self.assertIn("gop-size=60", fast)
        portal = pipeline_args("portal", (2200, 1440), 12000, "nvcuda", 7, 42, (2560, 1440))
        self.assertIn("do-timestamp=true", portal)
        self.assertIn("skip-to-first=true", portal)
        self.assertIn("video/x-raw,width=2560,height=1440", portal)   # native size pinned before the scaler
        self.assertLess(portal.index("video/x-raw,width=2560,height=1440"), portal.index("videoscale"))


def _nals(data):
    parts = data.split(SC4)[1:]
    return parts


class X11Source(unittest.TestCase):
    def test_x11_area_becomes_inclusive_corners(self):
        args = pipeline_args("x11", (2200, 1440), 10000, "x264", fps=60, x11_area=(2880, 0, 1920, 1080), cursor="hidden")
        head = args[2:args.index("!")]
        self.assertEqual(head, ["ximagesrc", "use-damage=false", "show-pointer=false", "startx=2880", "starty=0", "endx=4799", "endy=1079"])
        self.assertIn("video/x-raw,framerate=60/1", args)


if __name__ == "__main__":
    unittest.main()
