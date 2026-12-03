"""One session with one tablet: pair, handshake, keep-alive, video out, pen and touch in.

The tablet is the server and drives the handshake with requests. This module
answers them from docs/protocol.md. Everything the tablet sends is untrusted:
sizes are capped in protocol.py, unknown requests close the session.
"""

import asyncio
import logging
import socket
import struct
import time

from . import protocol as p

log = logging.getLogger(__name__)

PAIRING_PORT = 50110
WIFI_PORTS = (54113, 54837)    # control, data: tablet not cabled
CABLE_PORTS = (54112, 54836)   # control, data: tablet cabled (ignores the other pair)
BACKLOG_HIGH, BACKLOG_LOW = 20, 4   # tablet pictures waiting to decode: healthy runs peaked at 13, one that froze reached 62
ENCODE_NVENC = 32              # a label to the tablet; it picks this one and decodes standard H.264


class SessionError(Exception):
    """The session ended and the reason is for the user."""


class Disconnected(SessionError):
    """The tablet closed the link. Not a fault."""


async def _connect(host, port, timeout):
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return reader, writer


async def pair(host, code, port=PAIRING_PORT, timeout=5.0):
    """Send the passcode. The tablet shows it and changes it every 30 seconds; it takes the current and the previous one."""
    try:
        reader, writer = await _connect(host, port, timeout)
    except (OSError, asyncio.TimeoutError) as e:
        raise SessionError("cannot reach the tablet pairing port (%s). Is Instant Pen Display mode open on the tablet?" % (getattr(e, "strerror", None) or "timed out"))
    try:
        writer.write(struct.pack(">ii", 1, int(code)))
        reply = await asyncio.wait_for(reader.readexactly(5), timeout)
    except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
        raise SessionError("no pairing answer from the tablet")
    finally:
        writer.close()
    kind, accepted = struct.unpack(">ib", reply)
    if kind != 2:
        raise SessionError("unexpected pairing answer")
    if accepted != 1:
        raise SessionError("the tablet rejected the code. Codes change every 30 seconds; type the one on screen now")


def pace(skipping, backlog, key):
    """(send this picture?, skipping afterwards). Once skipping, the stream can only restart at a key picture."""
    if not skipping and backlog > BACKLOG_HIGH:
        skipping = True
    if skipping and key and backlog <= BACKLOG_LOW:
        skipping = False
    return not skipping, skipping


class Session:
    def __init__(self, host, feed, *, ports=WIFI_PORTS, code=None, pairing_port=PAIRING_PORT, canvas=(2200, 1440),
                 on_stylus=None, on_touch=None, idle_timeout=10.0, handshake_timeout=10.0, display_timeout=5.0,
                 keepalive_interval=1.0):
        self.host, self.feed, self.code, self.pairing_port = host, feed, code, pairing_port
        self.control_port, self.data_port = ports
        self.canvas = canvas
        self.on_stylus, self.on_touch = on_stylus, on_touch
        self.idle_timeout, self.handshake_timeout = idle_timeout, handshake_timeout
        self.display_timeout, self.keepalive_interval = display_timeout, keepalive_interval
        self._seq = 0
        self._saw_pen = False
        self._saw_touch = False
        self._last_queue_report = None
        self._backlog, self._backlog_at = 0, 0.0   # tablet pictures waiting to decode, and when it said so
        self._tasks = set()
        self._result = None
        self._control = self._data = None   # (reader, writer)
        self._control_lock = asyncio.Lock()
        self._got_client_info = asyncio.Event()
        self._connect_complete = asyncio.Event()
        self._display_started = asyncio.Event()

    async def run(self):
        """Run until the tablet leaves or something goes wrong. Ends by raising SessionError, ProtocolError or VideoError."""
        self._result = asyncio.get_running_loop().create_future()
        try:
            if self.code is not None:
                await pair(self.host, self.code, self.pairing_port)
                log.info("paired")
            await self._open()
            self._spawn(self._control_loop())
            self._spawn(self._data_loop())
            self._spawn(self._watchdog())
            await self._result
        finally:
            for t in self._tasks:
                t.cancel()
            for pair_ in (self._control, self._data):   # closed before the wait, so no task stays stuck on a dead link
                if pair_:
                    pair_[1].close()
            # bounded: a stop once hung here after the tablet froze (cause not found); never block the cleanup after it
            stuck = (await asyncio.wait(self._tasks, timeout=3))[1] if self._tasks else ()
            if stuck:
                log.warning("%d session tasks did not stop within 3 s; leaving them", len(stuck))

    async def _open(self):
        hint = " Try %s." % ("without --cable-attached" if self.control_port == CABLE_PORTS[0] else "--cable-attached")
        try:
            self._control = await _connect(self.host, self.control_port, 5.0)
            header, payload = await self._read(self._control[0], 5.0)
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            raise SessionError("no greeting from the tablet on control port %d.%s" % (self.control_port, hint))
        if header.msg_id != p.Msg.CONNECT_PORT or header.kind != p.Kind.REQUEST:
            raise p.ProtocolError("first message was not CONNECT_PORT")
        named = p.parse_connect_port(payload)
        if named != self.data_port:   # the tablet's address field is ignored on purpose; the port is pinned
            raise SessionError("tablet named data port %d, expected %d.%s" % (named, self.data_port, hint))
        self._data = await _connect(self.host, self.data_port, 5.0)
        log.info("connected")

    # ---- plumbing ----

    def _spawn(self, coro):
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task):
        # no task returns normally while the session lives, so only a failure ends it
        if task.cancelled() or not task.exception() or self._result.done():
            return
        exc = task.exception()
        self._result.set_exception(Disconnected("the tablet closed the link") if isinstance(exc, ConnectionError) else exc)

    async def _read(self, reader, timeout, prefix=b""):
        head = p.unpack_header(prefix + await asyncio.wait_for(reader.readexactly(p.HEADER_SIZE - len(prefix)), timeout))
        payload = await asyncio.wait_for(reader.readexactly(head.length), timeout) if head.length else b""
        return head, payload

    async def _send_control(self, msg_id, kind, seq, payload=b""):
        async with self._control_lock:
            self._control[1].write(p.pack(msg_id, kind, seq, payload))
            await self._drain(self._control[1])

    async def _drain(self, writer):
        try:   # a tablet that keeps the socket open but stops reading must not hang the session
            await asyncio.wait_for(writer.drain(), self.idle_timeout)
        except asyncio.TimeoutError:
            raise SessionError("the tablet stopped reading for %d seconds" % self.idle_timeout)

    def _next_seq(self):
        self._seq += 1
        return self._seq

    async def _watchdog(self):
        """Every wait has a deadline and a clear message (docs/design.md, review outcome 1)."""
        for event, seconds, message in (
                (self._got_client_info, 5.0, "the tablet did not start the handshake. Restart Instant Pen Display mode on the tablet"),
                (self._connect_complete, self.handshake_timeout, "the handshake did not finish"),
                (self._display_started, self.display_timeout, "the tablet never asked for video")):
            try:
                await asyncio.wait_for(event.wait(), seconds)
            except asyncio.TimeoutError:
                raise SessionError(message)

    # ---- control socket ----

    async def _control_loop(self):
        reader = self._control[0]
        while True:
            try:
                header, payload = await self._read(reader, self.idle_timeout)
            except (asyncio.IncompleteReadError, ConnectionError):
                raise Disconnected("the tablet closed the link")
            except asyncio.TimeoutError:
                raise SessionError("the tablet went silent for %d seconds" % self.idle_timeout)
            await self._on_control(header, payload)

    def _reply_for(self, msg_id, payload):
        """The answer body for a tablet request, or None if the id is unknown."""
        w, h = self.canvas
        table = {
            p.Msg.SET_CLIENT_INFO: lambda: b"",
            p.Msg.GET_TOUCH_BOUNDARY: p.touch_boundary,
            p.Msg.GET_STYLUS_BOUNDARY: p.stylus_boundary,
            p.Msg.GET_ENCODE_MODE: lambda: p.encode_mode(ENCODE_NVENC),
            p.Msg.SET_ENCODE_MODE: lambda: b"",
            p.Msg.GET_VIRTUAL_DISPLAY: lambda: p.virtual_display([(w, h)]),
            p.Msg.SET_VIRTUAL_DISPLAY: lambda: b"",
            p.Msg.GET_DISPLAY_LIST: lambda: p.display_list([p.display_record(w, h)]),
        }
        if msg_id == p.Msg.SET_ENCODE_MODE and len(payload) != 4:
            raise p.ProtocolError("SET_ENCODE_MODE payload must be 4 bytes")
        build = table.get(msg_id)
        return build() if build else None

    async def _on_control(self, header, payload):
        msg = header.msg_id
        if msg == p.Msg.KEEP_ALIVE:
            return   # the tablet echoes our keep-alive
        if msg == p.Msg.FRAME_QUEUE_COUNT:
            report = p.parse_frame_queue_count(payload)
            self._backlog, self._backlog_at = report[0], time.monotonic()
            if report != self._last_queue_report:   # logged only when it changes
                log.debug("tablet queue: %d to decode, %d to render, %d ms receive, %d ms decode", *report)
                self._last_queue_report = report
            return
        if msg == p.Msg.STOP_DISPLAY:
            raise Disconnected("the tablet stopped the display")
        if header.kind == p.Kind.REQUEST and msg == p.Msg.START_DISPLAY:
            if not self._display_started.is_set():
                self._display_started.set()
                self._spawn(self._stream(header))
        elif header.kind == p.Kind.REQUEST:
            body = self._reply_for(msg, payload)
            if body is None:
                raise p.ProtocolError("unknown request id %d from the tablet" % msg)
            if msg == p.Msg.SET_CLIENT_INFO:
                self._got_client_info.set()
            await self._send_control(msg, p.Kind.RESPONSE, header.seq, body)
        elif msg == p.Msg.CONNECT_COMPLETE:
            if not self._connect_complete.is_set():
                self._connect_complete.set()
                await self._send_control(p.Msg.SERVER_ENV_INFO, p.Kind.NOTIFICATION, self._next_seq(), p.server_env_info())
                self._spawn(self._keepalive())
        else:
            log.debug("ignored message id %d kind %d", msg, header.kind)

    async def _keepalive(self):
        # the tablet ends the session after about 22 s without one; we send one per second
        while True:
            await self._send_control(p.Msg.KEEP_ALIVE, p.Kind.NOTIFICATION, self._next_seq())
            await asyncio.sleep(self.keepalive_interval)

    # ---- video out ----

    async def _stream(self, request):
        try:
            setup = await self.feed.wait_setup(self.display_timeout)
        except asyncio.TimeoutError:
            raise SessionError("the encoder produced no key picture")
        await self._send_control(p.Msg.START_DISPLAY, p.Kind.RESPONSE, request.seq, p.start_display_response(setup))
        self.feed.begin_streaming()
        log.info("streaming %dx%d", *self.canvas)
        writer, frame, skipping = self._data[1], 0, False
        rate_start, rate_frames = time.monotonic(), 0
        while True:
            try:
                picture = await asyncio.wait_for(self.feed.next(), self.idle_timeout)
            except asyncio.TimeoutError:
                raise SessionError("the encoder stopped producing pictures")
            backlog = self._backlog if time.monotonic() - self._backlog_at < 1.0 else 0   # an old report says nothing
            send, now_skipping = pace(skipping, backlog, picture.key)
            if now_skipping != skipping:
                log.info("tablet %s (%d pictures waiting to decode)", "behind: pausing the video" if now_skipping else "caught up: video resumed", backlog)
                skipping = now_skipping
            if not send:
                continue
            writer.write(p.pack(p.Msg.SCREEN_EVENT, p.Kind.DATA, frame & 0xFFFFFFFF, p.screen_event_payload(picture.data)))
            await self._drain(writer)
            frame += 1
            now = time.monotonic()
            if now - rate_start >= 1.0:   # pictures per second actually written, for comparing Wi-Fi and cable
                log.debug("sent %d pictures in %.1f s", frame - rate_frames, now - rate_start)
                rate_start, rate_frames = now, frame

    # ---- data socket: pen and touch ----

    async def _data_loop(self):
        reader = self._data[0]
        gaps, last, report = [], None, time.monotonic()   # pen arrival gaps, to compare cable and Wi-Fi (debug)
        sock = self._data[1].get_extra_info("socket")
        # Linux only: ack pen data at once; over adb this removed 40 ms stalls (pen gaps p95 21.8 to 12.2 ms)
        quickack = getattr(socket, "TCP_QUICKACK", None)
        while True:
            try:
                first = await reader.readexactly(1)   # idle time between records is fine; a half record is not
                header, payload = await self._read(reader, self.idle_timeout, prefix=first)
                if quickack is not None and sock is not None:
                    sock.setsockopt(socket.IPPROTO_TCP, quickack, 1)   # Linux turns it off again, so set it after every read
            except (asyncio.IncompleteReadError, ConnectionError):
                raise Disconnected("the tablet closed the data link")
            except asyncio.TimeoutError:
                raise SessionError("the tablet sent half a message and stopped")
            if header.msg_id == p.Msg.STYLUS_EVENT:
                event = p.parse_stylus(payload)
                now = time.monotonic()
                if last is not None and now - last < 0.1:   # longer gaps are the pen out of range
                    gaps.append((now - last) * 1000)
                last = now
                if now - report >= 1 and len(gaps) > 20:
                    gaps.sort()
                    log.debug("pen: %d gaps, median %.1f ms, p95 %.1f ms, max %.1f ms, %d under 1 ms", len(gaps),
                              gaps[len(gaps) // 2], gaps[len(gaps) * 95 // 100], gaps[-1], sum(g < 1 for g in gaps))
                    gaps, report = [], now
                if not self._saw_pen:
                    self._saw_pen = True
                    log.info("first pen event received")
                if self.on_stylus:
                    self.on_stylus(event)
            elif header.msg_id == p.Msg.TOUCH_EVENT:
                contacts = p.parse_touch(payload)
                if not self._saw_touch:
                    self._saw_touch = True
                    log.info("first touch event received")
                if self.on_touch:
                    self.on_touch(contacts)
            else:   # e.g. the sidebar modifier keys (id 103): not handled yet, shown so the layout can be captured
                log.debug("unhandled data message id %d, %d bytes: %s", header.msg_id, header.length, payload[:32].hex())
