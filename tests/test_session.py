"""A fake tablet (server side of docs/protocol.md) drives a real Session over localhost."""

import asyncio
import shutil
import struct
import unittest

from movinkpad_host import protocol as p
from movinkpad_host import session as s
from movinkpad_host import video

SETUP = b"\x00\x00\x00\x01g\x00\x00\x00\x01h"


class FakeFeed:
    """Stands in for VideoFeed: a codec setup and a few pictures."""

    def __init__(self):
        self.streaming = False
        self.stopped = False

    async def wait_setup(self, timeout):
        return SETUP

    def begin_streaming(self):
        self.streaming = True

    async def next(self):
        await asyncio.sleep(0.01)
        return type("Pic", (), {"data": b"\x00\x00\x00\x01\x65frame", "key": True})()


async def read_msg(reader):
    head = p.unpack_header(await reader.readexactly(20), max_payload=p.MAX_VIDEO_PAYLOAD)
    return head, await reader.readexactly(head.length)


class FakeTablet:
    """Pairing, control and data servers on free localhost ports. Records what the host sent."""

    def __init__(self, passcode=123456, ask_unknown=False, reset_at_end=False, oversize_video=False):
        self.passcode, self.ask_unknown, self.reset_at_end, self.oversize_video = passcode, ask_unknown, reset_at_end, oversize_video
        self.replies, self.keepalives, self.frames = {}, 0, 0
        self.env_len = self.setup_reply = None
        self.stylus_sent = False
        self._data_ready = asyncio.Event()
        self.data_writer = None

    async def start(self):
        self.pairing = await asyncio.start_server(self._pairing, "127.0.0.1", 0)
        self.control = await asyncio.start_server(self._control, "127.0.0.1", 0)
        self.data = await asyncio.start_server(self._data, "127.0.0.1", 0)
        port = lambda srv: srv.sockets[0].getsockname()[1]
        self.ports = (port(self.control), port(self.data))
        self.pairing_port = port(self.pairing)

    async def stop(self):
        for srv in (self.pairing, self.control, self.data):
            srv.close()

    async def _pairing(self, reader, writer):
        kind, code = struct.unpack(">ii", await reader.readexactly(8))
        writer.write(struct.pack(">ib", 2, 1 if (kind, code) == (1, self.passcode) else 0))
        await writer.drain()
        writer.close()

    async def _data(self, reader, writer):
        self.data_writer = writer
        if self.oversize_video:   # a hostile tablet announces a 1 MiB video message to the host
            writer.write(p.HEADER.pack(p.MAGIC, p.Msg.SCREEN_EVENT, p.Kind.DATA, 1, 1 << 20, 0))
        self._data_ready.set()
        try:
            while True:
                head, _ = await read_msg(reader)
                if head.msg_id == p.Msg.SCREEN_EVENT:
                    self.frames += 1
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def _control(self, reader, writer):
        try:
            await self._control_body(reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
            pass   # the host left first, which several tests want

    async def _control_body(self, reader, writer):
        def send(msg_id, kind, seq, payload=b""):
            writer.write(p.pack(msg_id, kind, seq, payload))
        send(p.Msg.CONNECT_PORT, p.Kind.REQUEST, 1, struct.pack("<III", 0x0100007F, 0, self.ports[1]))
        await asyncio.wait_for(self._data_ready.wait(), 5)
        seq = 10
        for msg_id, payload in ((p.Msg.SET_CLIENT_INFO, b"\0" * 774), (p.Msg.GET_TOUCH_BOUNDARY, b""), (p.Msg.GET_STYLUS_BOUNDARY, b""),
                                (p.Msg.GET_ENCODE_MODE, b""), (p.Msg.SET_ENCODE_MODE, struct.pack("<i", 32)),
                                (p.Msg.GET_VIRTUAL_DISPLAY, b""), (p.Msg.SET_VIRTUAL_DISPLAY, b"\0" * 129), (p.Msg.GET_DISPLAY_LIST, b"")):
            seq += 1
            send(msg_id, p.Kind.REQUEST, seq, payload)
            head, body = await asyncio.wait_for(read_msg(reader), 5)   # one answer before the next question, like the real tablet
            assert (head.msg_id, head.kind, head.seq) == (msg_id, p.Kind.RESPONSE, seq), head
            self.replies[msg_id] = body
        send(p.Msg.CONNECT_COMPLETE, p.Kind.NOTIFICATION, 99)
        send(p.Msg.START_DISPLAY, p.Kind.REQUEST, 100, b"\0" * 512)
        await writer.drain()
        if self.ask_unknown:
            send(77, p.Kind.REQUEST, 101)
            await writer.drain()
        try:
            while self.frames < 3 or self.keepalives < 3:
                head, body = await asyncio.wait_for(read_msg(reader), 5)
                if head.msg_id == p.Msg.SERVER_ENV_INFO:
                    self.env_len = len(body)
                elif head.msg_id == p.Msg.KEEP_ALIVE:
                    self.keepalives += 1
                elif head.msg_id == p.Msg.START_DISPLAY:
                    self.setup_reply = body
                    # the screen is up: send one pen hover event on the data socket
                    ev = struct.pack("<hB7h", 2, pen_in_range, 100, 200, 0, 0, 0, 0, 0)
                    self.data_writer.write(p.pack(p.Msg.STYLUS_EVENT, p.Kind.DATA, 1, ev))
                    self.stylus_sent = True
        except (asyncio.IncompleteReadError, ConnectionError):
            return
        if self.reset_at_end:
            writer.transport.abort()   # sends a TCP reset, not a clean close
        else:
            writer.close()


pen_in_range = 16


def make_session(tablet, feed, got, **kw):
    kw.setdefault("idle_timeout", 2.0)   # the fake tablet is silent between steps; the real one sends frame counts 10 times a second
    return s.Session("127.0.0.1", feed, ports=tablet.ports, code=tablet.passcode, pairing_port=tablet.pairing_port,
                     on_stylus=got.append, keepalive_interval=0.05, **kw)


class Pacing(unittest.TestCase):
    def test_pauses_when_the_tablet_falls_behind_and_resumes_only_at_a_key_picture(self):
        steps = [(5, False, True), (25, False, False), (25, True, False), (2, False, False), (10, True, False), (3, True, True), (3, False, True)]
        skipping, sent = False, []
        for backlog, key, want in steps:   # (tablet backlog, key picture?, should it be sent?)
            send, skipping = s.pace(skipping, backlog, key)
            sent.append(send)
        self.assertEqual(sent, [w for _, _, w in steps])


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_handshake_video_keepalive_and_pen(self):
        tablet, feed, got = FakeTablet(), FakeFeed(), []
        await tablet.start()
        try:
            with self.assertRaises(s.Disconnected):
                await asyncio.wait_for(make_session(tablet, feed, got).run(), 10)
        finally:
            await tablet.stop()
        self.assertEqual(tablet.replies[p.Msg.GET_TOUCH_BOUNDARY].hex(), "010a0000ff7f0000ff7f000a")
        self.assertEqual(len(tablet.replies[p.Msg.GET_DISPLAY_LIST]), 5 + 1242)
        self.assertEqual(tablet.env_len, 976)                              # SERVER_ENV_INFO came before video
        self.assertEqual(tablet.setup_reply, struct.pack("<i", len(SETUP)) + SETUP)
        self.assertTrue(feed.streaming)
        self.assertGreaterEqual(tablet.keepalives, 3)
        self.assertGreaterEqual(tablet.frames, 3)
        self.assertEqual((got[0].x, got[0].y, got[0].flags), (100, 200, 16))   # pen event reached the callback

    @unittest.skipUnless(shutil.which("gst-launch-1.0"), "needs GStreamer")
    async def test_real_encoder_pictures_reach_the_tablet(self):
        try:
            encoder = video.find_encoder()
        except video.VideoError:
            self.skipTest("no H.264 encoder")
        tablet = FakeTablet()
        feed = video.VideoFeed(video.pipeline_args("test", (2200, 1440), 4000, encoder))
        await tablet.start()
        await feed.start()
        try:
            with self.assertRaises(s.Disconnected):
                await asyncio.wait_for(make_session(tablet, feed, [], idle_timeout=15.0).run(), 25)
        finally:
            await feed.stop()
            await tablet.stop()
        self.assertTrue(tablet.setup_reply.startswith(struct.pack("<i", len(tablet.setup_reply) - 4)))
        self.assertGreaterEqual(tablet.frames, 3)

    async def test_a_task_that_will_not_stop_cannot_hang_the_cleanup(self):
        release = []

        class Stubborn(s.Session):
            async def _watchdog(self):
                while not release:   # ignores cancel, like whatever hung a real stop once
                    try:
                        await asyncio.sleep(0.05)
                    except asyncio.CancelledError:
                        pass
        tablet = FakeTablet()
        await tablet.start()
        try:
            sess = Stubborn("127.0.0.1", FakeFeed(), ports=tablet.ports, code=tablet.passcode, pairing_port=tablet.pairing_port,
                            keepalive_interval=0.05, idle_timeout=2.0)
            run = asyncio.ensure_future(sess.run())
            done, _ = await asyncio.wait([run], timeout=8)   # not wait_for: that would wait on the stuck task too
            self.assertIn(run, done)
            with self.assertRaises(s.Disconnected):
                run.result()
        finally:
            release.append(1)
            await tablet.stop()

    async def test_wrong_passcode_stops_before_the_control_port(self):
        tablet = FakeTablet(passcode=111111)
        await tablet.start()
        try:
            sess = s.Session("127.0.0.1", FakeFeed(), ports=tablet.ports, code=222222, pairing_port=tablet.pairing_port)
            with self.assertRaisesRegex(s.SessionError, "rejected"):
                await sess.run()
        finally:
            await tablet.stop()

    async def test_unknown_request_closes_the_session(self):
        tablet = FakeTablet(ask_unknown=True)
        await tablet.start()
        try:
            with self.assertRaisesRegex(p.ProtocolError, "unknown request id 77"):
                await asyncio.wait_for(make_session(tablet, FakeFeed(), []).run(), 10)
        finally:
            await tablet.stop()

    async def test_tablet_reset_is_a_disconnect_not_an_error(self):
        tablet = FakeTablet(reset_at_end=True)
        await tablet.start()
        try:
            with self.assertRaises(s.Disconnected):
                await asyncio.wait_for(make_session(tablet, FakeFeed(), []).run(), 10)
        finally:
            await tablet.stop()

    async def test_inbound_video_message_is_refused(self):
        tablet = FakeTablet(oversize_video=True)
        await tablet.start()
        try:
            with self.assertRaisesRegex(p.ProtocolError, "over cap"):
                await asyncio.wait_for(make_session(tablet, FakeFeed(), []).run(), 10)
        finally:
            await tablet.stop()

    async def test_stalled_half_message_ends_the_session(self):
        tablet = FakeTablet()
        await tablet.start()
        sess = make_session(tablet, FakeFeed(), [], idle_timeout=0.5)

        class Mute:   # the fake control side writes a pen event here after START_DISPLAY; swallow it
            def write(self, data):
                pass

        async def half(reader, writer):
            tablet.data_writer = Mute()
            writer.write(b"\x0e")        # one byte of a header, then silence
            tablet._data_ready.set()
            await asyncio.sleep(5)
        tablet.data.close()
        tablet.data = await asyncio.start_server(half, "127.0.0.1", tablet.ports[1])
        try:
            with self.assertRaisesRegex(s.SessionError, "half a message"):
                await asyncio.wait_for(sess.run(), 10)
        finally:
            await tablet.stop()

    async def test_data_port_is_pinned(self):
        tablet = FakeTablet()
        await tablet.start()
        try:
            sess = s.Session("127.0.0.1", FakeFeed(), ports=(tablet.ports[0], tablet.ports[1] + 1), code=tablet.passcode,
                             pairing_port=tablet.pairing_port)
            with self.assertRaisesRegex(s.SessionError, "expected"):
                await asyncio.wait_for(sess.run(), 10)
        finally:
            await tablet.stop()


if __name__ == "__main__":
    unittest.main()
