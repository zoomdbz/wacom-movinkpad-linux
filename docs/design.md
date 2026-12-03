# Host design (draft for review, 2026-12-03)

Goal: a Linux program that makes the MovinkPad 11 act as a pen display. It connects to the tablet, sends a live picture of a screen, and turns the tablet's pen and touch events into a virtual tablet device on the desktop. MIT licensed, standard library first, low friction to install and to adopt.

## Layers (each one testable on its own)

1. `protocol` (pure code, no sockets). Pack and unpack the 20-byte header. Build the messages in `protocol.md`: responses to the tablet's requests, SERVER_ENV_INFO, KEEP_ALIVE, the START_DISPLAY response, video packets. Parse STYLUS_EVENT and TOUCH_EVENT. Caps every length the tablet sends (a hostile or broken tablet must not make the host allocate or loop without limit). Tests use golden byte strings taken from our live runs.
2. `session` (asyncio, standard library). Pair on the pairing port. Open the control and data connections. Run the handshake as a small state machine driven by the tablet's requests. Send KEEP_ALIVE once per second. Answer START_DISPLAY. Expose three hooks: video frames out, pen events in, touch events in. One session per tablet. Clean shutdown on error: close both sockets, stop the video child process, remove the virtual devices.
3. `video` (separate process). A GStreamer command line that captures a screen and encodes H.264 (constrained baseline, no B frames, a key picture every second, SPS and PPS before each key picture), written to a pipe as Annex B. The host splits it into pictures and sends them as SCREEN_EVENT packets. Pluggable source: `test` (test pattern), `portal` (Wayland screen cast through the desktop portal and PipeWire), later `kms`. Encoder: `nvh264enc` if present, else `openh264enc` or `x264enc`.
4. `pen` (uinput). Create a virtual pen tablet device and a virtual touchscreen, write events with the Linux evdev interface. Coordinates arrive in the range the host declared (0..32767) and map straight to the device range. Which monitor the device belongs to is the compositor's job (COSMIC needs the device mapped to the output; the README tells the user how).
5. `cli`. `movinkpad-host --ip ADDR --source test|portal`. The code is read from the terminal at start, never from the command line, never logged, never stored.

## Decisions to review

- Language: Python 3 standard library for the first version, because the protocol is still moving and many people can read and run it. A Rust or C rewrite is possible later; the protocol layer and its tests are the part that carries over.
- No third-party Python packages. uinput is driven with plain `ioctl` calls on `/dev/uinput`. This avoids licence and install friction.
- GStreamer and FFmpeg are used only as separate programs, so their licences do not touch the host.
- The tablet has no known way to ask for a new key picture (see open questions in `protocol.md`), so the encoder emits one every second, and the host also sends one right after START_DISPLAY.
- Extended mode (a real second monitor of 2200 x 1440) is out of scope for v1. v1 mirrors one existing output. The tablet already dictates the size; v1 scales the captured output to it.
- Pairing and discovery: v1 takes the tablet's address from the user. Discovery through mDNS (`_instant_pen_display._tcp`) can come later.

## Safety and trust

- The tablet protocol sends the pairing code in clear and has no encryption. The host says this once at start, and works only with an address the user typed. No automatic scanning.
- Everything the tablet sends is untrusted input: sizes are capped, unknown message ids are logged and ignored, nothing the tablet sends is ever executed or used as a path.
- The virtual devices are created only while a session runs and are removed at exit.
- No vendor code, assets or keys in the repository.

## Test plan

- Protocol: golden vectors for every message in `protocol.md` that we have seen on the wire; round-trip tests; fuzz of the parser with random bytes (must never raise anything but a clean protocol error).
- Session: a fake tablet server in the tests that follows `protocol.md` (the tablet side of the handshake, keep-alive check with the 22 second rule shortened by a parameter). The host must complete the handshake, answer START_DISPLAY and survive the fake tablet dropping the link.
- Video: split the saved test stream into pictures, check count, key pictures and that SPS and PPS are found.
- Pen: unit test of the event translation (tablet event to evdev event list). A real uinput test is skipped when `/dev/uinput` is not writable.
- Live test on a real tablet: manual, needs a fresh code each run.

## Review outcomes (2026-12-03, two independent reviews, no disagreements)

Changes to the draft above, in order of weight:

1. **Session deadlines.** Every wait has a timeout and a clear error: SET_CLIENT_INFO must arrive within 5 s of the data connect (else tell the user to restart Instant Pen Display mode on the tablet), the handshake must finish within 10 s, and START_DISPLAY within 5 s of CONNECT_COMPLETE. Unknown, duplicate or out-of-order requests are logged and the session is closed, never ignored silently. Validate the message kind, the sequence number, signed lengths and the payload shape before use. Bound every queue and allocation (control payloads at most 64 KiB; video queue holds at most a few pictures and drops old ones).
2. **START_DISPLAY gating.** The tablet asks about 0.3 s after connect, so the capture and encoder must already be running, and the answer is sent only when the encoder has produced SPS, PPS and a first key picture. Drop encoder output until a picture that starts with SPS. Order of work: portal permission and encoder first, then ask for the pairing code, then pair at once (the code lives about 60 s).
3. **Key pictures.** The tablet has no known request for a new key picture. The encoder emits an IDR every second with SPS and PPS repeated, the host parses complete pictures across pipe reads (a read is not a picture), and sends an IDR right at the start. Access unit delimiters (NAL type 9) are removed before sending; every other NAL stays.
4. **Encoder.** Tested here: `nvcudah264enc gop-size=30 b-frames=0 preset=p1 tune=ultra-low-latency zero-reorder-delay=true` with constrained baseline gives a valid stream (SPS before each IDR). `nvh264enc` fails here with "Selected preset not supported". Set an explicit bitrate cap. Fallbacks: `openh264enc`, then `x264enc`. The encode mode mask the host offers is only a label to the tablet (we offered NVENC while sending OpenH264 output and it worked); always offer the label the tablet picks (NVENC, 32).
5. **Aspect ratio.** Never stretch. Encode at the source's aspect ratio, put the real size in the display record, and map pen coordinates through the same letterbox. Check on the real tablet whether the pen range covers the picture or the whole screen.
6. **Pen devices.** Two virtual devices with stable names: a pen tablet (direct-input property, BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS and BTN_STYLUS2, absolute X and Y with a non-zero resolution, pressure, tilt X and Y, distance) and a type-B multitouch screen (slots and tracking ids, up to 10 contacts). On disconnect or cancel, release every tool and contact. Ship the pen first; touch has not been seen on the wire yet.
7. **Privileges.** The network part never runs as root. `/dev/uinput` access is the only privilege needed: on the dev box it already has an ACL for the user. The README tells others to use a scoped udev `uaccess` rule for the user, never a world-writable device. The virtual devices exist only while a session runs.
8. **Trust model.** A typed address does not authenticate the tablet, and the protocol sends the code in clear. A rogue endpoint could receive screen contents and inject input, so the host says this at start, reads the code without echo, talks only to the address the user typed (the CONNECT_PORT address field is ignored: the tablet names 127.0.0.1, the host connects to the typed address and the named port), and recommends a trusted network until an authenticated transport is known.
9. **Ports per transport (settled 2026-12-03).** The pair depends on whether the cable is attached to the tablet: cabled uses control 54112 and data 54836 and the tablet ignores the other pair; not cabled uses 54113 and 54837 and works for a full session. The control listener does not need pairing for its greeting. The host takes `--cable-attached` to choose the pair, pins the data port to the pair (it ignores the address and does not follow the port the greeting names if it differs), and says which pair to try when no greeting arrives.
10. **Test plan trimmed.** Keep: one fake-tablet test replaying the observed handshake through keep-alive and START_DISPLAY (with the 22 s limit shortened by a parameter); one pen-translation test; one test that splits a real encoded stream into pictures. Golden vectors only for messages that carry layout risk (display record, boundary replies, SERVER_ENV_INFO, stylus event). No broad fuzz suite in v1: the parser has size caps and raises one error type.
11. **Language.** Python standard library for control and input, native tools for capture and encode. Change only if measurements show a need.
12. **Clarified in protocol.md.** The disconnect after missed keep-alives is 11 checks 2 s apart (about 22 s, observed 22.2 s). The "non-network" port pair label is a code name, not proof of the transport.

## As built (v0.1, 2026-12-03)

- `session` deviates from review outcome 1 in one place: unknown NOTIFICATION or DATA messages are logged at debug level and ignored; only an unknown REQUEST closes the session (an unanswered request would hang the tablet, a stray notification cannot). KEEP_ALIVE echoes and FRAME_QUEUE_COUNT are ignored by id whatever their kind.
- The tablet may ask for START_DISPLAY again after a display change. Not seen; the host answers the first one and ignores later ones.
- Pairing runs right after the user types the code; the encoder is started just before, and the START_DISPLAY answer waits (up to 5 s) for the first key picture.
- One frame of latency: a picture is handed out when the next one starts, because a pipe has no frame boundaries. To remove it, switch the encoder side to length-prefixed frames.
- Touch is on by default (`--no-touch` turns it off). Single-finger touch was confirmed on a real tablet; multi-finger is not tested.
- Pen tilt A is treated as X and tilt B as Y (inferred). The pen range is assumed to cover the whole tablet screen and is mapped through the letterbox (to check on hardware).
- Fit: `--fit fill` (default) stretches the source to the canvas; `--fit letterbox` keeps its shape. The first live run showed that without a pinned source size the portal source adopts the canvas size and the compositor stretches it, so the native size is pinned before the scaler. The tablet's pen range was measured on hardware: it spans the whole visible picture (raw 0 to 32767 on both axes).
