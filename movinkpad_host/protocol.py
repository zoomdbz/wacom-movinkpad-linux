"""Wire format for the tablet protocol. Pure code: no sockets, no threads.

Layout comes from docs/protocol.md (our own observations). Every length the
tablet sends is checked against a cap before use.
"""

import struct
from dataclasses import dataclass
from enum import IntEnum

MAGIC = 14
HEADER_SIZE = 20
HEADER = struct.Struct("<IhhIII")  # magic, id, kind, seq, length, error
MAX_CONTROL_PAYLOAD = 64 * 1024
MAX_VIDEO_PAYLOAD = 8 * 1024 * 1024  # one picture; a 2200x1440 key picture was 133 KB in our tests
TABLET_MAX_PICTURE = 1_000_000  # the tablet's read buffer is 1 MiB; a bigger message made it drop the link (its log: "Read buffer is insufficient : 1048576")
DISPLAY_RECORD_SIZE = 1242
MAX_CONTACTS = 10   # what the host told the tablet it accepts


class ProtocolError(Exception):
    """Bad bytes from the other side. Callers close the session on this."""


class Kind(IntEnum):
    REQUEST = 0
    RESPONSE = 1
    NOTIFICATION = 2
    DATA = 3


class Msg(IntEnum):
    CONNECT_PORT = 1
    SET_CLIENT_INFO = 2
    GET_STYLUS_BOUNDARY = 4
    GET_TOUCH_BOUNDARY = 5
    GET_DISPLAY_LIST = 6
    START_DISPLAY = 7
    KEEP_ALIVE = 8
    CONNECT_COMPLETE = 9
    DISPLAY_CHANGED = 10
    FRAME_QUEUE_COUNT = 12
    SERVER_ENV_INFO = 13
    GET_ENCODE_MODE = 20
    SET_ENCODE_MODE = 21
    STOP_DISPLAY = 24
    GET_VIRTUAL_DISPLAY = 25
    SET_VIRTUAL_DISPLAY = 26
    STYLUS_EVENT = 100
    TOUCH_EVENT = 101
    SCREEN_EVENT = 102


@dataclass(frozen=True)
class Header:
    msg_id: int
    kind: int
    seq: int
    length: int
    error: int


def pack(msg_id, kind, seq, payload=b"", error=0):
    """One complete message: header plus payload."""
    return HEADER.pack(MAGIC, msg_id, kind, seq, len(payload), error) + payload


def unpack_header(data, max_payload=MAX_CONTROL_PAYLOAD):
    """Parse 20 header bytes. The payload length must fit max_payload (the host never receives video, so the default is small)."""
    if len(data) != HEADER_SIZE:
        raise ProtocolError("header must be %d bytes, got %d" % (HEADER_SIZE, len(data)))
    magic, msg_id, kind, seq, length, error = HEADER.unpack(data)
    if magic != MAGIC:
        raise ProtocolError("bad magic %d" % magic)
    if kind not in iter(Kind):
        raise ProtocolError("bad kind %d" % kind)
    if length > max_payload:
        raise ProtocolError("payload %d over cap %d" % (length, max_payload))
    return Header(msg_id, kind, seq, length, error)


def parse_frame_queue_count(payload):
    """The tablet's backlog report, about 10 per second: (frames received not yet decoded, frames waiting to render,
    average receive latency ms, average decode latency ms)."""
    if len(payload) != 16:
        raise ProtocolError("FRAME_QUEUE_COUNT payload must be 16 bytes, got %d" % len(payload))
    return struct.unpack("<4i", payload)


def parse_connect_port(payload):
    """The tablet's CONNECT_PORT payload: (address, unused, port). The host ignores the address."""
    if len(payload) != 12:
        raise ProtocolError("CONNECT_PORT payload must be 12 bytes, got %d" % len(payload))
    _addr, _unused, port = struct.unpack("<III", payload)
    if not 0 < port < 65536:
        raise ProtocolError("bad port %d" % port)
    return port


# ---- replies the host sends ----

def touch_boundary(contact_ids=(1, 10), x=(0, 32767), y=(0, 32767), contacts=(0, 10)):
    return struct.pack("<bbhhhhbb", contact_ids[0], contact_ids[1], x[0], x[1], y[0], y[1], contacts[0], contacts[1])


def stylus_boundary(x=(0, 32767), y=(0, 32767), pressure=(0, 8191), tilt_x=(-9000, 9000), tilt_y=(-9000, 9000)):
    # wire order: all minimums first, then all maximums
    return struct.pack("<10h", x[0], y[0], pressure[0], tilt_x[0], tilt_y[0], x[1], y[1], pressure[1], tilt_x[1], tilt_y[1])


def encode_mode(mask):
    return struct.pack("<i", mask)


def virtual_display(sizes, display_id=1):
    """129 bytes: id, flag, count, then up to ten (width, height, flag) entries."""
    if not 1 <= len(sizes) <= 10:
        raise ProtocolError("virtual display needs 1 to 10 entries")
    body = struct.pack("<ibi", display_id, 0, len(sizes))
    body += b"".join(struct.pack("<3i", w, h, 1) for w, h in sizes)
    return body.ljust(129, b"\0")


def display_record(width, height, name="DISPLAY1"):
    """One 1242-byte display record. Offsets are in docs/protocol.md section 5."""
    if len(name) > 255:
        raise ProtocolError("display name too long")
    rec = bytearray(DISPLAY_RECORD_SIZE)
    struct.pack_into("<4i", rec, 0, 0, 0, width, height)
    struct.pack_into("<ii", rec, 22, width, height)  # actual size: zero here gives a 0 px wide frame
    struct.pack_into("<ii", rec, 38, 1, len(name))   # primary flag, name length
    rec[46:46 + 2 * len(name)] = name.encode("utf-16-le")
    struct.pack_into("<i", rec, 1074, 1)             # selected: without it the tablet never asks for video
    return bytes(rec)


def display_list(records, state=1, topology_mode=1, paths=1):
    return struct.pack("<hbbb", state, topology_mode, paths, len(records)) + b"".join(records)


def _text(value, chars):
    if len(value) > chars:
        raise ProtocolError("text over %d chars" % chars)
    return value.encode("utf-16-le").ljust(chars * 2, b"\0") + struct.pack("<i", len(value))


def server_env_info(os_version="Linux", language="en-US", program="movinkpad-host", cpu="unknown",
                    memory="unknown", ident="00000000-0000-4000-8000-000000000001", os_type=0):
    """976 bytes: six text fields, then the host OS type (0 unknown, 1 Windows, 2 macOS)."""
    return (_text(os_version, 128) + _text(language, 85) + _text(program, 64) + _text(cpu, 128)
            + _text(memory, 32) + _text(ident, 37) + struct.pack("<i", os_type))


def start_display_response(codec_setup):
    """int32 size, then SPS and PPS in Annex B form."""
    return struct.pack("<i", len(codec_setup)) + codec_setup


def screen_event_payload(picture):
    """One H.264 picture (Annex B) wrapped for the data socket."""
    return struct.pack("<hii", 3, 0, len(picture)) + picture


# ---- events the tablet sends ----

@dataclass(frozen=True)
class Stylus:
    state: int      # 1 began, 2 moved, 3 stationary, 4 ended, 5 cancelled
    flags: int      # 1 tip, 2 barrel, 4 eraser, 8 invert, 16 in range, 32 and 64 other buttons
    x: int
    y: int
    pressure: int
    tilt_a: int
    tilt_b: int
    rotation: int
    distance: int


@dataclass(frozen=True)
class Contact:
    state: int
    flags: int
    contact_id: int
    x: int
    y: int


def parse_stylus(payload):
    if len(payload) != 17:
        raise ProtocolError("stylus event must be 17 bytes, got %d" % len(payload))
    return Stylus(*struct.unpack("<hB7h", payload))


def parse_touch(payload):
    if not payload or payload[0] > MAX_CONTACTS or len(payload) != 1 + 8 * payload[0]:
        raise ProtocolError("touch event size does not match its contact count, or too many contacts")
    contacts = [Contact(*struct.unpack_from("<hBBhh", payload, 1 + 8 * i)) for i in range(payload[0])]
    if len({c.contact_id for c in contacts}) != len(contacts):
        raise ProtocolError("touch event repeats a contact id")
    return contacts
