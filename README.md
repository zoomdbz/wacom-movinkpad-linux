# MovinkPad Linux host (work in progress)

An open-source Linux host for the Wacom MovinkPad 11 "Instant Pen Display" mode, so the tablet can act as a pen display for a Linux desktop. MIT licensed.

Status: the protocol is documented and a test sender has shown video on a real tablet over Wi-Fi. The real host (screen capture, pen input through uinput) is not written yet.

## Contents

- `docs/protocol.md`: the wire protocol, written from our own observations of our own device. The host is built from this file only.
- `tools/probe_video.py`: a prototype that pairs, runs the handshake, answers the tablet and sends a test video stream. Usage: `python3 -I probe_video.py <tablet ip> <6-digit code shown on the tablet>`. It needs `tools/vid/test.h264`, made by `tools/make_test_stream.sh` (needs GStreamer with openh264 or nvh264enc).

## Clean room

Nothing from the vendor app (code, assets, keys, packages, decompiled text) belongs in this repository. Keep observations (docs) and our own code separate. Not affiliated with or endorsed by Wacom.

## Safety

Use it only with a tablet you own on a network you control. The pairing code is sent in clear text by the tablet's own protocol; do not use it on untrusted networks.
