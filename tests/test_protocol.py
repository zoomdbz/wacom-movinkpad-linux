import struct
import unittest

from movinkpad_host import protocol as p


class GoldenBytes(unittest.TestCase):
    """Bytes below were captured from a real tablet, or are the exact bytes it accepted from us."""

    def test_frame_queue_count(self):
        self.assertEqual(p.parse_frame_queue_count(bytes.fromhex("05000000010000001e0000000c000000")), (5, 1, 30, 12))
        with self.assertRaises(p.ProtocolError):
            p.parse_frame_queue_count(b"\x00" * 12)

    def test_connect_port_greeting(self):
        # tablet greeting payload: 127.0.0.1, 0, data port 54836
        self.assertEqual(p.parse_connect_port(bytes.fromhex("0100007f0000000034d60000")), 54836)

    def test_boundary_replies_the_tablet_accepted(self):
        self.assertEqual(p.touch_boundary().hex(), "010a0000ff7f0000ff7f000a")
        self.assertEqual(p.stylus_boundary().hex(), "000000000000d8dcd8dcff7fff7fff1f28232823")
        self.assertEqual(p.encode_mode(32).hex(), "20000000")

    def test_stylus_event_hover(self):
        s = p.parse_stylus(bytes.fromhex("0200107a34aa3200005014ac0d00000000"))
        self.assertEqual((s.state, s.flags, s.x, s.y, s.pressure), (2, 16, 13434, 12970, 0))
        self.assertEqual((s.tilt_a, s.tilt_b), (5200, 3500))


class Framing(unittest.TestCase):
    def test_header_round_trip(self):
        msg = p.pack(p.Msg.KEEP_ALIVE, p.Kind.NOTIFICATION, 7, b"ab")
        h = p.unpack_header(msg[:20])
        self.assertEqual((h.msg_id, h.kind, h.seq, h.length, h.error), (8, 2, 7, 2, 0))
        self.assertEqual(msg[20:], b"ab")

    def test_bad_input_is_rejected(self):
        good = p.pack(p.Msg.KEEP_ALIVE, p.Kind.NOTIFICATION, 1)
        for bad in (good[:19], b"\x0f" + good[1:],                                   # short, bad magic
                    p.HEADER.pack(14, 8, 9, 1, 0, 0),                                 # bad kind
                    p.HEADER.pack(14, 8, 2, 1, p.MAX_CONTROL_PAYLOAD + 1, 0)):        # length over cap
            with self.assertRaises(p.ProtocolError):
                p.unpack_header(bad)
        # inbound video is refused at the control cap; the tablet-side reader of our pictures raises the cap
        big = p.HEADER.pack(14, 102, 3, 1, p.MAX_CONTROL_PAYLOAD + 1, 0)
        with self.assertRaises(p.ProtocolError):
            p.unpack_header(big)
        p.unpack_header(big, max_payload=p.MAX_VIDEO_PAYLOAD)

    def test_touch_size_must_match_count(self):
        one = struct.pack("<hBBhh", 1, 7, 2, 100, 200)
        self.assertEqual(p.parse_touch(b"\x01" + one)[0].contact_id, 2)
        two_same = b"\x02" + one + one
        for bad in (b"", b"\x02" + one, b"\x01" + one[:-1], two_same, bytes([255]) + one * 255):
            with self.assertRaises(p.ProtocolError):
                p.parse_touch(bad)


class Builders(unittest.TestCase):
    def test_display_record_fields_sit_at_the_documented_offsets(self):
        rec = p.display_record(2200, 1440, "DISPLAY1")
        self.assertEqual(len(rec), 1242)
        self.assertEqual(struct.unpack_from("<4i", rec, 0), (0, 0, 2200, 1440))
        self.assertEqual(struct.unpack_from("<ii", rec, 22), (2200, 1440))   # actual size
        self.assertEqual(struct.unpack_from("<i", rec, 1074), (1,))          # selected
        self.assertEqual(rec[46:62].decode("utf-16-le"), "DISPLAY1")
        reply = p.display_list([rec])
        self.assertEqual(len(reply), 5 + 1242)  # the 1247 bytes the tablet accepted

    def test_fixed_sizes_the_tablet_expects(self):
        self.assertEqual(len(p.server_env_info()), 976)
        self.assertEqual(len(p.virtual_display([(1920, 1080)])), 129)
        self.assertEqual(p.start_display_response(b"\0" * 28), struct.pack("<i", 28) + b"\0" * 28)
        pic = b"\x00\x00\x00\x01\x65"
        self.assertEqual(p.screen_event_payload(pic), struct.pack("<hii", 3, 0, 5) + pic)
        with self.assertRaises(p.ProtocolError):
            p.server_env_info(os_version="x" * 129)


if __name__ == "__main__":
    unittest.main()
