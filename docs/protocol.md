# MovinkPad Instant Pen Display: wire protocol notes (our own words)

Status 2026-12-03. Source: our own live tests against our own MovinkPad 11 tablet (Instant Pen Display app 1.4.12) and our static reading of its app. Every row of evidence is kept in a private evidence ledger (its ids appear in brackets). This file holds observations only. The host code is written from this file, not from the Wacom app. Marks: (O) observed live, (C) read from code or disassembly and not yet seen on the wire, (I) inferred.

No Wacom code, assets, keys, packages or decompiled text belong in the host repository. The host is MIT licensed.

## 1. Roles and ports

The tablet is the server. The PC connects to it. All TCP. [L9 L20 L25]

| Port | Name | Purpose |
|---|---|---|
| mDNS `_instant_pen_display._tcp` port 50111 | discovery | service name is a small JSON text with the model name and an id (O) |
| 50110 | pairing | passcode check (O) |
| 54112 | CONTROL | USB-style control link, requests and notifications (O) |
| 54113 | NET_CONTROL | twin of CONTROL used when no cable is attached (O) |
| 54836 | DATA | video to the tablet, pen and touch back (O) |
| 54837 | NET_DATA | twin of DATA used when no cable is attached (O) |

Which pair is live depends on whether the USB cable is attached to the tablet, not on the route the PC uses (O, L85 to L88):

- Cable attached: the tablet serves 54112 and 54836 and ignores the other pair (nothing arrived for 75 s on 54113).
- No cable: 54113 and 54837 work for a full session, video included.
- Do not mix the pairs inside one session. The CONNECT_PORT greeting names the data port that belongs to the control port you reached.

## 2. Pairing (50110) [L10 L11 L27 L28 L52]

1. The tablet shows a 6-digit passcode. It is a time code that changes every 30 seconds. The tablet accepts the current and the previous one, so a code lives at most about 60 s. The PC cannot compute it. The user types it in.
2. PC connects and sends two big-endian int32: `1`, then the passcode as a number.
3. Tablet replies 5 bytes: big-endian int32 `2`, then one byte, 1 accepted, 0 rejected. Read in a loop until all 5 bytes arrived.
4. The control listener does not check the pairing: its greeting arrives with no pairing at all (O, L85 L86). Whether the data socket or the video need it is not tested. Pairing lifetime is not tested.

## 3. Message frame (control and data sockets) [L32 L83]

Every message starts with a 20-byte little-endian header:

| Offset | Type | Field |
|---|---|---|
| 0 | int32 | constant 14 (meaning unknown) |
| 4 | int16 | message id |
| 6 | int16 | kind: 0 REQUEST, 1 RESPONSE, 2 NOTIFICATION, 3 DATA |
| 8 | int32 | sequence number |
| 12 | int32 | payload length |
| 16 | int32 | error code (0 = success) |

A response copies the id and the sequence number of the request. The tablet's own sequence counter is global and keeps rising across connections. Read the stream by header then exactly `length` bytes.

Message ids: 1 CONNECT_PORT, 2 SET_CLIENT_INFO, 3 SET_STYLUS_INFO (unused), 4 GET_STYLUS_BOUNDARY, 5 GET_TOUCH_BOUNDARY, 6 GET_DISPLAY_LIST, 7 START_DISPLAY, 8 KEEP_ALIVE, 9 CONNECT_COMPLETE, 10 DISPLAY_CHANGED, 12 FRAME_QUEUE_COUNT, 13 SERVER_ENV_INFO, 20 GET_ENCODE_MODE, 21 SET_ENCODE_MODE, 24 STOP_DISPLAY, 25 GET_VIRTUAL_DISPLAY, 26 SET_VIRTUAL_DISPLAY, 27 KEY_EXCHANGE, 100 STYLUS_EVENT, 101 TOUCH_EVENT, 102 SCREEN_EVENT. Ids 200 and up belong to the Windows agent and never reach the tablet (C).

Error codes: 11 PC app too old, 12 PC app too new, 31 another client connected, 1001 key reset [L55].

## 4. Session sequence that works [L67 L74 L76 L79 L80 L84]

All steps observed live (O).

1. Pair on 50110.
2. Connect CONTROL 54112. The tablet sends a REQUEST CONNECT_PORT (id 1) with a 12-byte payload: int32 127.0.0.1, int32 0, int32 data port (54836).
3. Connect DATA (the port named in the greeting) and send nothing yet. The host does not answer the greeting itself; the working sessions never did (O).
4. The tablet sends SET_CLIENT_INFO (id 2, 774 bytes: app type and model name). Answer with an empty RESPONSE.
5. Tablet sends these requests, each one only after the previous answer:
   - GET_TOUCH_BOUNDARY (5). Answer 12 bytes: int8 contact id min, int8 max, int16 x min, x max, y min, y max, int8 contacts min, int8 max. We used 1, 10, 0, 32767, 0, 32767, 0, 10.
   - GET_STYLUS_BOUNDARY (4). Answer 20 bytes, ten int16 in this order: x min, y min, pressure min, x tilt min, y tilt min, x max, y max, pressure max, x tilt max, y tilt max. We used 0, 0, 0, -9000, -9000, 32767, 32767, 8191, 9000, 9000.
   - GET_ENCODE_MODE (20). Answer int32 bit mask of codecs the PC can send: 1 MPEG2, 2 MPEG4, 4 H264 OpenH264, 8 H264 x264, 16 QSV, 32 NVENC, 64 AMF, 128 to 1024 HEVC variants. The tablet picks 32 if offered, else 4, else 16, else 2 (C for the order, O for 32).
   - SET_ENCODE_MODE (21), payload the chosen int32. Answer empty.
   - GET_VIRTUAL_DISPLAY (25). Answer 129 bytes: int32 id, int8 flag, int32 count, then ten 12-byte entries (int32 width, int32 height, int32 flag).
   - SET_VIRTUAL_DISPLAY (26), 129 bytes in the same layout. The tablet fills entry 0 with its own screen size (2200 x 1440) and entry 1 with half of it. Answer empty. So the tablet dictates the size of the second display.
   - GET_DISPLAY_LIST (6). Answer is described in section 5.
6. After the display list the tablet sends CONNECT_COMPLETE (9, notification). It also sends FRAME_QUEUE_COUNT (12) about 10 times per second from then on (16 bytes, four int32 counters; non-zero while frames flow).
7. The PC must now send SERVER_ENV_INFO (id 13, notification, section 6). Only then does the tablet open its video screen. Without it the tablet shows "receiving connection request" and spins.
8. The PC must send KEEP_ALIVE (id 8, notification, empty) at least once every 2 seconds on CONTROL. We send one per second. The tablet echoes each. After 10 missed 2-second periods (22 s) the tablet ends the session. [L76]
9. When its screen is up the tablet sends START_DISPLAY (id 7, REQUEST) on CONTROL, payload 512 bytes: the display name from the display record (256 UTF-16LE characters).
10. PC answers with a RESPONSE: int32 N, then N bytes of codec setup data (SPS and PPS, Annex B with 4-byte start codes). [L81]
11. PC sends video frames (section 7) on DATA. The tablet sends pen and touch events on DATA (section 8).

## 5. Display list record [L66 L71 L79]

Reply payload: int16 display state (0 off, 1 on, 2 dimmed), int8 topology mode, int8 topology path count, int8 display count N, then N records of exactly 1242 bytes. We send N = 1, state 1, mode 1, paths 1. Fields we set in a record (all little-endian int32 unless noted):

| Record offset | Meaning |
|---|---|
| 0, 4 | x, y position |
| 8, 12 | width, height |
| 22, 26 | actual width, actual height (MUST be the real size, else the tablet makes a 0 px wide frame and stays black) |
| 38 | primary flag (1) |
| 42 | length of the display name in characters |
| 46 | display name, 256 UTF-16LE characters (512 bytes) |
| 1074 | selected flag (MUST be 1 or the tablet never asks for START_DISPLAY) |

The rest of the record (rotation, a device name, five mode entries) was left as zeros and the tablet accepted it (O). Unknown what each remaining field changes.

## 6. SERVER_ENV_INFO (id 13, notification) [L47 L75 L79]

976 bytes. Six text fields, each a fixed array of UTF-16LE characters followed by an int32 count of the characters used, in this order: OS version (128 chars), OS language (85), program version (64), CPU (128), memory (32), a 37-char id. Then int32 host OS type: 0 unknown, 1 Windows, 2 macOS. There is no Linux value. We send 0 and the tablet accepts it; it only shows generic shortcut hints (O).

## 7. Video (SCREEN_EVENT id 102, kind DATA 3) [L82 L84]

Header sequence number = frame number (the tablet uses it modulo 1024 as a timing slot). Payload: int16 packet type (3 = H264), int32 (ignored by the tablet, we send 0), int32 size, then `size` bytes of one picture in Annex B (4-byte start codes). Start each key picture with SPS and PPS in the stream. Send access unit delimiters out. Tested: constrained baseline, level 5, 2200 x 1440, a key picture every 30 frames, 30 fps, no B frames. The tablet decoded and drew it (O). Not tested: rate and bitrate limits, other profiles, 60 fps, damaged frames, how the tablet asks for a new key picture (C: not found yet).

## 8. Pen and touch (tablet to PC, kind DATA) [L40 L45 L84]

STYLUS_EVENT (id 100), payload 17 bytes, little-endian: int16 state (1 began, 2 moved, 3 stationary, 4 ended, 5 cancelled), uint8 flags (1 tip, 2 barrel button, 4 eraser, 8 invert, 16 in range, 32 and 64 other buttons), then int16 x, y, pressure, tilt A, tilt B, rotation, distance. Pen events arrive even when the pen only hovers (O, state 2 with the in-range flag). Position and pressure are scaled to the ranges the PC gave in the boundary replies (x and y to 0..32767 as we declared, pressure to 0..8191) (C for the scaling rule; live values looked consistent). Rotation is degrees times 100.

TOUCH_EVENT (id 101): uint8 contact count, then per contact 8 bytes: int16 state, uint8 flags, uint8 contact id, int16 x, int16 y (C, no touch seen on the wire yet).

## 9. Open questions

- USB path: a full session works through `adb forward` without KEY_EXCHANGE (O, December 2026). Still open: what KEY_EXCHANGE (id 27) carries and when the vendor host sends it.
- How the tablet asks for a key picture after loss, and whether the PC must send STOP_DISPLAY or DISPLAY_CHANGED on a resolution change.
- Meaning of the int32 in the video packet, of the constant 14, and of the unset fields of the display record.
- Pairing lifetime and whether it is bound to the PC address.
- Everything about a live screen source (not protocol): capture, encode, a second display, pen mapping on COSMIC.
