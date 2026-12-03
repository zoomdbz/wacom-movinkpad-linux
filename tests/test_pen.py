import asyncio
import os
import struct
import unittest

from movinkpad_host import pen
from movinkpad_host.protocol import Contact, Stylus

CANVAS = (2200, 1440)


def hover(x=16384, y=16384, flags=pen.IN_RANGE):
    return Stylus(state=2, flags=flags, x=x, y=y, pressure=0, tilt_a=5200, tilt_b=-3500, rotation=0, distance=0)


def down(**kw):
    return Stylus(**{**hover().__dict__, "flags": pen.IN_RANGE | pen.TIP, "pressure": 4000, **kw})


class Letterbox(unittest.TestCase):
    def test_wide_source_gets_bars_top_and_bottom(self):
        m = pen.Mapper((1280, 720), CANVAS)          # picture is 2200 x 1237.5, bars of 101.25 px
        self.assertEqual(m(0, 0), (0, 0))             # on the top bar: clamps to the picture edge
        self.assertEqual(m(32767, 32767), (32767, 32767))
        self.assertEqual(m(16383, 16383)[1], 16383)   # the middle stays the middle
        # a point exactly on the picture's top edge maps to 0, one step lower is above 0
        edge = round(101.25 / 1440 * 32767)
        self.assertEqual(m(0, edge)[1], 0)
        self.assertGreater(m(0, edge + 50)[1], 0)

    def test_same_aspect_is_identity(self):
        m = pen.Mapper(CANVAS, CANVAS)
        self.assertEqual(m(12345, 23456), (12345, 23456))


class FakeDevice:
    def __init__(self, name, keys, axes):
        self.events = []

    def emit(self, events):
        self.events += events

    def close(self):
        pass


class Debounce(unittest.IsolatedAsyncioTestCase):
    def make(self, side_buttons=True):
        made = []
        def factory(*a):
            made.append(FakeDevice(*a))
            return made[-1]
        return pen.Devices(pen.Mapper(CANVAS, CANVAS), None, side_buttons, factory), made[0]

    async def test_flags_zero_flicker_around_a_button_does_not_drop_the_tool(self):
        dev, fake = self.make()
        dev.stylus(hover())
        dev.stylus(hover(flags=0))                      # the tablet's flicker
        dev.stylus(hover(flags=pen.IN_RANGE | pen.BUTTON_3))
        await asyncio.sleep(pen.PROXIMITY_GRACE * 2)
        self.assertNotIn((pen.EV_KEY, pen.BTN_TOOL_PEN, 0), fake.events)
        self.assertIn((pen.EV_KEY, pen.BTN_STYLUS2, 1), fake.events)

    async def test_closed_devices_ignore_late_events_and_cancel_the_timer(self):
        dev, fake = self.make()
        dev.stylus(hover())
        dev.stylus(hover(flags=0))     # arms the release timer
        dev.close()
        n = len(fake.events)
        dev.stylus(hover())            # late event after close
        dev.stylus(hover(flags=0))
        await asyncio.sleep(pen.PROXIMITY_GRACE * 2)
        self.assertEqual(len(fake.events), n)

    async def test_flags_zero_that_lasts_releases_the_tool(self):
        dev, fake = self.make()
        dev.stylus(hover())
        dev.stylus(hover(flags=0))
        await asyncio.sleep(pen.PROXIMITY_GRACE * 2)
        self.assertIn((pen.EV_KEY, pen.BTN_TOOL_PEN, 0), fake.events)

    async def test_third_side_button_and_the_off_switch(self):
        dev, fake = self.make()
        dev.stylus(hover(flags=pen.IN_RANGE | pen.BUTTON_4))
        self.assertIn((pen.EV_KEY, pen.BTN_STYLUS3, 1), fake.events)
        dev, fake = self.make(side_buttons=False)
        dev.stylus(hover(flags=pen.IN_RANGE | pen.BUTTON_4 | pen.BARREL))
        self.assertEqual([e for e in fake.events if e[1] in (pen.BTN_STYLUS, pen.BTN_STYLUS2, pen.BTN_STYLUS3)], [])


class Trim(unittest.TestCase):
    def test_trim_stretches_the_inner_range_to_the_edges_and_keeps_the_center(self):
        m = pen.Mapper(CANVAS, CANVAS, trim=0.01)
        edge = round(0.01 * pen.RAW_MAX)
        self.assertEqual(m(edge, edge), (0, 0))
        self.assertEqual(m(pen.RAW_MAX - edge, pen.RAW_MAX - edge), (pen.OUT_MAX, pen.OUT_MAX))
        self.assertEqual(m(16383, 16383), (16383, 16383))
        self.assertEqual(m(0, 0), (0, 0))   # outside the picture clamps


class PenEvents(unittest.TestCase):
    def setUp(self):
        self.state = pen.PenState(pen.Mapper(CANVAS, CANVAS))

    def keys(self, events):
        return [(c, v) for t, c, v in events if t == pen.EV_KEY]

    def test_hover_then_touch_then_leave(self):
        ev = self.state.update(hover())
        self.assertEqual(self.keys(ev), [(pen.BTN_TOOL_PEN, 1)])
        self.assertIn((pen.EV_ABS, pen.ABS_PRESSURE, 0), ev)
        self.assertIn((pen.EV_ABS, pen.ABS_TILT_X, 5200), ev)      # centidegrees, passed through
        self.assertIn((pen.EV_ABS, pen.ABS_TILT_Y, -3500), ev)
        ev = self.state.update(down())
        self.assertEqual(self.keys(ev), [(pen.BTN_TOUCH, 1)])
        self.assertIn((pen.EV_ABS, pen.ABS_PRESSURE, 4000), ev)
        self.assertEqual(self.keys(self.state.update(Stylus(4, 0, 0, 0, 0, 0, 0, 0, 0))),
                         [(pen.BTN_TOUCH, 0), (pen.BTN_TOOL_PEN, 0)])   # out of range lets go of everything

    def test_eraser_swaps_the_tool_and_cancel_releases(self):
        self.state.update(hover())
        ev = self.state.update(down(flags=pen.IN_RANGE | pen.TIP | pen.ERASER | pen.BARREL))
        self.assertEqual(self.keys(ev)[:2], [(pen.BTN_TOOL_PEN, 0), (pen.BTN_TOOL_RUBBER, 1)])
        self.assertIn((pen.BTN_STYLUS, 1), self.keys(ev))
        ev = self.state.update(down(state=pen.CANCELLED))
        self.assertEqual(set(self.keys(ev)), {(pen.BTN_TOUCH, 0), (pen.BTN_STYLUS, 0), (pen.BTN_TOOL_RUBBER, 0)})

    def test_button_events_come_before_axes(self):
        ev = self.state.update(down())
        first_axis = min(i for i, e in enumerate(ev) if e[0] == pen.EV_ABS)
        self.assertLess(max(i for i, e in enumerate(ev) if e[0] == pen.EV_KEY), first_axis)

    def test_wild_values_are_clamped(self):
        ev = self.state.update(down(x=-5, y=40000, pressure=30000, tilt_a=30000))
        self.assertIn((pen.EV_ABS, pen.ABS_X, 0), ev)
        self.assertIn((pen.EV_ABS, pen.ABS_Y, pen.OUT_MAX), ev)
        self.assertIn((pen.EV_ABS, pen.ABS_PRESSURE, pen.PRESSURE_MAX), ev)
        self.assertIn((pen.EV_ABS, pen.ABS_TILT_X, pen.TILT_MAX), ev)


class Uinput(unittest.TestCase):
    def test_event_record_is_the_kernel_size(self):
        self.assertEqual(pen.EVENT.size, 24 if struct.calcsize("l") == 8 else 16)   # struct input_event

    def test_ended_releases_even_with_stale_flags(self):
        state = pen.PenState(pen.Mapper(CANVAS, CANVAS))
        state.update(down())
        ev = state.update(down(state=pen.ENDED))
        self.assertIn((pen.EV_KEY, pen.BTN_TOUCH, 0), ev)

    @unittest.skipUnless(os.access("/dev/uinput", os.W_OK), "needs write access to /dev/uinput")
    def test_real_device_accepts_whole_events(self):
        dev = pen.Devices(pen.Mapper(CANVAS, CANVAS), pen.Mapper(CANVAS, CANVAS))   # emit() raises on a short write
        try:
            dev.stylus(hover())
            dev.stylus(down())
            dev.contacts([Contact(1, 0, 3, 100, 200)])
        finally:
            dev.release_all()
            dev.close()


class TouchEdgeCases(unittest.TestCase):
    def test_ended_finger_frees_its_slot_before_a_new_one_starts(self):
        t = pen.TouchState(pen.Mapper(CANVAS, CANVAS))
        t.update([Contact(1, 0, i, 100, 100) for i in range(10)])           # all ten slots busy
        ev = t.update([Contact(1, 0, 20, 5, 5), Contact(4, 0, 0, 0, 0)])    # new finger listed before the ended one
        self.assertIn((pen.EV_ABS, pen.ABS_MT_POSITION_X, 5), ev[:0] + ev)  # the new finger was not dropped

    def test_tracking_ids_of_held_fingers_are_not_reused(self):
        t = pen.TouchState(pen.Mapper(CANVAS, CANVAS))
        t.update([Contact(1, 0, 1, 10, 10)])
        held = t._ids[1]
        t._tracking = held - 1                                              # force the counter back onto the held id
        t.update([Contact(1, 0, 2, 20, 20)])
        self.assertNotEqual(t._ids[2], held)


class TouchEvents(unittest.TestCase):
    def test_two_fingers_use_two_slots_and_release(self):
        t = pen.TouchState(pen.Mapper(CANVAS, CANVAS))
        ev = t.update([Contact(1, 0, 7, 100, 200), Contact(1, 0, 9, 300, 400)])
        slots = [v for _, c, v in ev if c == pen.ABS_MT_SLOT]
        self.assertEqual(slots, [0, 1])
        self.assertIn((pen.EV_KEY, pen.BTN_TOUCH, 1), ev)
        ev = t.update([Contact(4, 0, 7, 0, 0)])
        self.assertIn((pen.EV_ABS, pen.ABS_MT_TRACKING_ID, -1), ev)
        self.assertNotIn((pen.EV_KEY, pen.BTN_TOUCH, 0), ev)          # one finger is still down
        ev = t.release()
        self.assertIn((pen.EV_KEY, pen.BTN_TOUCH, 0), ev)


if __name__ == "__main__":
    unittest.main()
