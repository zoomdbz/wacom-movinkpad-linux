"""Pen and touch: turn tablet events into Linux input events (uinput, plain ioctl).

PenState and TouchState are pure: tablet event in, list of (type, code, value) out.
UInputDevice is the only part that touches /dev/uinput.
"""

import asyncio
import fcntl
import logging
import os
import struct

from .protocol import Contact, Stylus

log = logging.getLogger(__name__)

# Linux input codes (linux/input-event-codes.h, checked on the dev box)
EV_SYN, EV_KEY, EV_ABS = 0x00, 0x01, 0x03
SYN_REPORT = 0
ABS_X, ABS_Y, ABS_PRESSURE, ABS_TILT_X, ABS_TILT_Y = 0x00, 0x01, 0x18, 0x1A, 0x1B
ABS_MT_SLOT, ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_TRACKING_ID = 0x2F, 0x35, 0x36, 0x39
BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS, BTN_STYLUS2, BTN_STYLUS3 = 0x140, 0x141, 0x14A, 0x14B, 0x14C, 0x149
INPUT_PROP_DIRECT = 0x01
BUS_VIRTUAL = 0x06

# uinput ioctl numbers (linux/uinput.h): struct uinput_setup is 92 bytes, uinput_abs_setup is 28
UI_DEV_CREATE, UI_DEV_DESTROY = 0x5501, 0x5502
UI_DEV_SETUP, UI_ABS_SETUP = 0x405C5503, 0x401C5504
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_ABSBIT, UI_SET_PROPBIT = 0x40045564, 0x40045565, 0x40045567, 0x4004556E

EVENT = struct.Struct("@llHHi")   # struct input_event: native layout, 24 bytes on 64-bit Linux (time, type, code, value)

RAW_MAX = 32767        # the range the host told the tablet it would get (see protocol.stylus_boundary)
OUT_MAX = 32767
PRESSURE_MAX = 8191
TILT_MAX = 9000        # centidegrees, the range the host declared to the tablet
TILT_RES = 5730        # units per radian (57.2958 x 100): libinput reads nonzero tilt resolution this way
MAX_CONTACTS = 10

# stylus flags and states, from docs/protocol.md section 8
TIP, BARREL, ERASER, INVERT, IN_RANGE, BUTTON_3, BUTTON_4 = 1, 2, 4, 8, 16, 32, 64   # the three side switches are 2, 32 and 64 (seen on a real pen)
SIDE_BUTTONS = BARREL | BUTTON_3 | BUTTON_4
PROXIMITY_GRACE = 0.12   # seconds: the tablet reports flags 0 for a moment around every side-button press
ENDED, CANCELLED = 4, 5


class Mapper:
    """Tablet position to screen position when the picture is letterboxed inside the canvas.

    The tablet pen range is assumed to cover the whole tablet screen. This needs a check on a real tablet.
    Positions on the black bars clamp to the picture edge.
    """

    def __init__(self, source, canvas, raw_max=RAW_MAX, out_max=OUT_MAX, trim=0.0):
        """trim: fraction of the raw range at each edge that the picture does not reach (measured on one tablet, about 0.008)."""
        (sw, sh), (cw, ch) = source, canvas
        self._trim = trim
        scale = min(cw / sw, ch / sh)
        self._w, self._h = sw * scale, sh * scale
        self._ox, self._oy = (cw - self._w) / 2, (ch - self._h) / 2
        self._cw, self._ch, self._raw, self._out = cw, ch, raw_max, out_max

    def __call__(self, x, y):
        t = self._trim
        nx, ny = (x / self._raw - t) / (1 - 2 * t), (y / self._raw - t) / (1 - 2 * t)
        u = (nx * self._cw - self._ox) / self._w
        v = (ny * self._ch - self._oy) / self._h
        return round(min(max(u, 0.0), 1.0) * self._out), round(min(max(v, 0.0), 1.0) * self._out)


def _clamp(value, low, high):
    return min(max(value, low), high)


class PenState:
    """Remembers which tool and buttons are down so only changes are reported as key events."""

    def __init__(self, mapper, side_buttons=True):
        self._map = mapper
        self._side_buttons = side_buttons
        self._tool = 0
        self._keys = {BTN_TOUCH: 0, BTN_STYLUS: 0, BTN_STYLUS2: 0, BTN_STYLUS3: 0}

    def update(self, s: Stylus):
        if s.state in (ENDED, CANCELLED) or not s.flags & (IN_RANGE | TIP):
            return self.release()
        tool = BTN_TOOL_RUBBER if s.flags & (ERASER | INVERT) else BTN_TOOL_PEN
        touching = int(bool(s.flags & TIP) or s.pressure > 0)
        events = []
        if tool != self._tool:
            if self._tool:
                events.append((EV_KEY, self._tool, 0))
            events.append((EV_KEY, tool, 1))
            self._tool = tool
        x, y = self._map(_clamp(s.x, 0, RAW_MAX), _clamp(s.y, 0, RAW_MAX))
        keep = self._side_buttons
        events += self._set_keys({BTN_TOUCH: touching, BTN_STYLUS: int(keep and bool(s.flags & BARREL)),   # buttons before axes, as the input docs ask
                                  BTN_STYLUS2: int(keep and bool(s.flags & BUTTON_3)),
                                  BTN_STYLUS3: int(keep and bool(s.flags & BUTTON_4))})
        events += [(EV_ABS, ABS_X, x), (EV_ABS, ABS_Y, y),
                   (EV_ABS, ABS_PRESSURE, _clamp(s.pressure, 0, PRESSURE_MAX) if touching else 0),
                   (EV_ABS, ABS_TILT_X, _clamp(s.tilt_a, -TILT_MAX, TILT_MAX)),   # centidegrees on the wire
                   (EV_ABS, ABS_TILT_Y, _clamp(s.tilt_b, -TILT_MAX, TILT_MAX))]   # which tilt is X is inferred
        return events

    def release(self):
        """Pen left range, was cancelled, or the session ended: let go of everything."""
        events = self._set_keys({k: 0 for k in self._keys})
        if self._tool:
            events.append((EV_KEY, self._tool, 0))
            events.append((EV_ABS, ABS_PRESSURE, 0))
            self._tool = 0
        return events

    def _set_keys(self, wanted):
        events = [(EV_KEY, code, v) for code, v in wanted.items() if self._keys[code] != v]
        self._keys.update(wanted)
        return events


class TouchState:
    """Type B multitouch: one slot per finger. Wire meaning of the touch states is not yet seen on a tablet."""

    def __init__(self, mapper):
        self._map = mapper
        self._slots = {}   # tablet contact id -> slot
        self._ids = {}     # tablet contact id -> tracking id
        self._tracking = 0
        self._current = None

    def update(self, contacts):
        events = []
        before = len(self._slots)
        for c in sorted(contacts, key=lambda c: c.state not in (ENDED, CANCELLED)):   # ended fingers first: frees their slots
            if c.state in (ENDED, CANCELLED):
                if c.contact_id in self._slots:
                    self._ids.pop(c.contact_id, None)
                    events += self._select(self._slots.pop(c.contact_id)) + [(EV_ABS, ABS_MT_TRACKING_ID, -1)]
                continue
            if c.contact_id not in self._slots:
                free = next((i for i in range(MAX_CONTACTS) if i not in self._slots.values()), None)
                if free is None:
                    continue
                self._slots[c.contact_id] = free
                self._tracking = (self._tracking + 1) % 65535
                while self._tracking in self._ids.values():   # never reuse the id of a finger that is still down
                    self._tracking = (self._tracking + 1) % 65535
                self._ids[c.contact_id] = self._tracking
                events += self._select(free) + [(EV_ABS, ABS_MT_TRACKING_ID, self._tracking)]
            x, y = self._map(_clamp(c.x, 0, RAW_MAX), _clamp(c.y, 0, RAW_MAX))
            events += self._select(self._slots[c.contact_id]) + [(EV_ABS, ABS_MT_POSITION_X, x), (EV_ABS, ABS_MT_POSITION_Y, y)]
        if bool(before) != bool(self._slots):
            events.append((EV_KEY, BTN_TOUCH, int(bool(self._slots))))
        return events

    def release(self):
        return self.update([Contact(CANCELLED, 0, cid, 0, 0) for cid in list(self._slots)])

    def _select(self, slot):
        if slot == self._current:
            return []
        self._current = slot
        return [(EV_ABS, ABS_MT_SLOT, slot)]


class UInputDevice:
    """One virtual input device. Created on open, removed on close."""

    def __init__(self, name, keys, axes):
        """axes: list of (code, minimum, maximum, resolution)."""
        self._fd = os.open("/dev/uinput", os.O_WRONLY | os.O_CLOEXEC)
        try:
            fcntl.ioctl(self._fd, UI_SET_EVBIT, EV_KEY)
            fcntl.ioctl(self._fd, UI_SET_EVBIT, EV_ABS)
            fcntl.ioctl(self._fd, UI_SET_PROPBIT, INPUT_PROP_DIRECT)
            for code in keys:
                fcntl.ioctl(self._fd, UI_SET_KEYBIT, code)
            for code, low, high, res in axes:
                fcntl.ioctl(self._fd, UI_SET_ABSBIT, code)
                fcntl.ioctl(self._fd, UI_ABS_SETUP, struct.pack("=H2x6i", code, 0, low, high, 0, 0, res))
            fcntl.ioctl(self._fd, UI_DEV_SETUP, struct.pack("=4H80sI", BUS_VIRTUAL, 0, 0, 1, name.encode(), 0))
            fcntl.ioctl(self._fd, UI_DEV_CREATE)
        except BaseException:
            os.close(self._fd)
            raise

    def emit(self, events):
        if events:
            data = b"".join(EVENT.pack(0, 0, t, c, v) for t, c, v in events) + EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0)
            if os.write(self._fd, data) != len(data):
                raise OSError("short write to /dev/uinput")

    def close(self):
        if self._fd is not None:
            fcntl.ioctl(self._fd, UI_DEV_DESTROY)
            os.close(self._fd)
            self._fd = None


class Devices:
    """The virtual pen, and optionally the virtual touchscreen, plus the state machines that feed them."""

    def __init__(self, pen_mapper, touch_mapper=None, side_buttons=True, factory=UInputDevice):
        """touch_mapper None means no virtual touchscreen. factory makes a device; tests pass a fake."""
        self._pen = self._touch = None
        self._was_down = False
        self._last_flags = None
        self._release_handle = None
        try:
            self._pen_state = PenState(pen_mapper, side_buttons)
            self._pen = factory("MovinkPad Pen", [BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS, BTN_STYLUS2, BTN_STYLUS3],
                                     [(ABS_X, 0, OUT_MAX, 100), (ABS_Y, 0, OUT_MAX, 100), (ABS_PRESSURE, 0, PRESSURE_MAX, 0),
                                      (ABS_TILT_X, -TILT_MAX, TILT_MAX, TILT_RES), (ABS_TILT_Y, -TILT_MAX, TILT_MAX, TILT_RES)])
            if touch_mapper:
                self._touch_state = TouchState(touch_mapper)
                self._touch = factory("MovinkPad Touch", [BTN_TOUCH],
                                           [(ABS_MT_SLOT, 0, MAX_CONTACTS - 1, 0), (ABS_MT_TRACKING_ID, 0, 65535, 0),
                                            (ABS_MT_POSITION_X, 0, OUT_MAX, 100), (ABS_MT_POSITION_Y, 0, OUT_MAX, 100)])
        except BaseException:
            self.close()
            raise

    def stylus(self, s):
        if self._pen is None:   # closed: a late event must not touch the device or arm the timer
            return
        if s.flags != self._last_flags:   # for diagnosis: which flag each side button sets
            log.debug("pen flags %#04x state %d", s.flags, s.state)
            self._last_flags = s.flags
        down = bool(s.flags & TIP)
        if down and not self._was_down:   # for calibration: tap the corners and read the raw numbers
            log.debug("pen down at raw %d,%d -> screen %s", s.x, s.y, self._pen_state._map(s.x, s.y))
        self._was_down = down
        if not s.flags & (IN_RANGE | TIP) and s.state not in (ENDED, CANCELLED):
            self._release_soon()   # flags 0 can be a flicker; only a lasting one means the pen left
            return
        self._cancel_release()
        self._pen.emit(self._pen_state.update(s))

    def _release_soon(self):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:   # no event loop (plain callers): release at once
            self._pen.emit(self._pen_state.release())
            return
        if self._release_handle is None:
            self._release_handle = loop.call_later(PROXIMITY_GRACE, self._release_now)

    def _release_now(self):
        self._release_handle = None
        if self._pen:
            self._pen.emit(self._pen_state.release())

    def _cancel_release(self):
        if self._release_handle:
            self._release_handle.cancel()
            self._release_handle = None

    def contacts(self, contacts):
        if self._touch:   # touch events are ignored unless the user asked for the touch device
            self._touch.emit(self._touch_state.update(contacts))

    def release_all(self):
        self._cancel_release()
        self._pen.emit(self._pen_state.release())
        if self._touch:
            self._touch.emit(self._touch_state.release())

    def close(self):
        self._cancel_release()
        for dev in (self._pen, self._touch):
            if dev:
                dev.close()
        self._pen = self._touch = None
