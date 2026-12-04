# MovinkPad Host

<img src="packaging/movinkpad-host.svg" align="right" width="96" alt="">

Use a Wacom MovinkPad 11 as a pen display on Linux. The tablet's "Instant Pen Display" mode needs a host program on the computer. Wacom ships hosts for Windows and macOS only. This is an independent, open-source host for Linux, written from our own observations of our own tablet. MIT licensed.

Not affiliated with or endorsed by Wacom. Wacom and MovinkPad are trademarks of their owner.

## Status

Version 0.1. Tested on one MovinkPad 11 and one COSMIC desktop. What has been checked, and how:

| Part | State |
|---|---|
| Pairing, handshake, keep-alive, video to the tablet | Works against a real tablet over Wi-Fi and USB |
| Desktop capture through the portal (COSMIC, PipeWire) | Works: the shared screen shows on the tablet |
| Pen: position, hover, tip | Works on COSMIC after the output mapping below; position errors are barely noticeable when the shared screen is the tablet's size (2200 x 1440) |
| Touch | Works on a real tablet: single finger and multi-finger (two-finger canvas rotate in Krita tested) |
| H.264 encoding (`nvcudah264enc`, `x264enc`, `openh264enc`) | Tested with real encoder output from all three |
| Pen pressure | Works on a real tablet (tested December 2026 on COSMIC) |
| Pen eraser (back end) | Works on a real tablet. Krita keeps a separate brush for the eraser end; pick an eraser for it once |
| Pen tilt | Works on a real tablet (Krita's Tablet Tester shows the tilt values change) |
| Pen barrel buttons | Two of the three work on a real tablet. The third (top) needs libinput 1.26 or newer; not yet tested on one |
| USB cable link | Works against a real tablet (`--usb`); 90 frames per second holds at 10 Mbit/s |
| Extended desktop (tablet as a second monitor) | Works on COSMIC: share a monitor output at the tablet's size (2200 x 1440) as its own screen; setup steps for other machines are not written yet |

The wire protocol is in [docs/protocol.md](docs/protocol.md), the design in [docs/design.md](docs/design.md).

## Requirements

- Linux with Python 3.11 or newer (standard library only)
- A Wayland desktop with PipeWire, `xdg-desktop-portal` and its ScreenCast backend for your desktop
- GStreamer 1.x command line tools, the PipeWire GStreamer plugin and an H.264 encoder
- PyGObject, for the screen share dialog
- Write access to `/dev/uinput` for your user (see Permissions)
- The tablet and the computer on the same network you trust

Run `movinkpad-host --check` first. It tests each part on your computer (it really encodes a test picture) and prints the install command for your distribution.

| Part | Debian, Ubuntu, Pop!_OS, Mint | Fedora | Arch, EndeavourOS, CachyOS |
|---|---|---|---|
| GStreamer tools | `gstreamer1.0-tools` | `gstreamer1` | `gstreamer` |
| Base plugins (scale, convert, rate) | `gstreamer1.0-plugins-base` | `gstreamer1-plugins-base` | `gst-plugins-base-libs` |
| PipeWire screen source | `gstreamer1.0-pipewire` | `pipewire-gstreamer` | `gst-plugin-pipewire` |
| `h264parse`, NVIDIA encoder | `gstreamer1.0-plugins-bad` | `gstreamer1-plugins-bad-free` | `gst-plugins-bad-libs` |
| H.264 encoder `openh264enc` | `gstreamer1.0-plugins-bad` | `gstreamer1-plugin-openh264` (fedora-cisco-openh264 repo) | `gst-plugins-bad` |
| H.264 encoder `x264enc` | `gstreamer1.0-plugins-ugly` | `gstreamer1-plugins-ugly` (RPM Fusion) | `gst-plugins-ugly` |
| PyGObject | `python3-gi` | `python3-gobject-base` | `python-gobject` |
| `ximagesrc`, only for `--source x11` | `gstreamer1.0-plugins-good` | `gstreamer1-plugins-good` | `gst-plugins-good` |
| `adb`, only for `--usb` | `adb` | `android-tools` | `android-tools` |
| `libinput` command, to read your version | `libinput-tools` | `libinput-utils` (not verified) | `libinput-tools` |

One encoder is enough: the NVIDIA one, `x264enc` or `openh264enc`. Package names were checked in December 2026 against Ubuntu 24.04's apt, Arch's package file lists and Fedora 44's package file lists.

Screen share portal backend, by desktop (same package name on all three families): GNOME `xdg-desktop-portal-gnome`, KDE `xdg-desktop-portal-kde`, Sway and other wlroots desktops `xdg-desktop-portal-wlr`, Hyprland `xdg-desktop-portal-hyprland` (Arch; not in Fedora's own repos), COSMIC `xdg-desktop-portal-cosmic`.

Known limits on other setups:

- Tested on COSMIC only. GNOME, KDE, Sway and Hyprland should work through the same portal; reports welcome.
- X11 sessions (Linux Mint Cinnamon, XFCE, MATE and others): the host picks `--source x11` by itself there, so no portal, PipeWire plugin or PyGObject is needed. It reads the screen straight from the X server with `ximagesrc`; pick a screen with `--x11-screen NAME` (default: the primary one, names as `xrandr` shows them). The pipeline is tested against XWayland, not yet on a real X11 desktop; reports welcome.
- The top pen button needs libinput 1.26 or newer. Ubuntu 24.04 ships 1.25: the pen works, that one button does not.
- `--output` (turn a screen on for the session) uses the desktop's own tool: `cosmic-randr` (COSMIC), `kscreen-doctor` (KDE), `wlr-randr` (Sway, Hyprland and other wlroots desktops) or `xrandr` (X11 sessions). Only COSMIC is tested; the others follow each tool's source code. GNOME has no command line tool for this, so `--output` is not available there.

## Install

First the packages for your distribution (names from the table above). `adb` is only needed for the USB cable.

Debian, Ubuntu, Pop!_OS, Linux Mint:

```sh
sudo apt install git gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-bad \
    gstreamer1.0-plugins-ugly gstreamer1.0-pipewire python3-gi adb
```

Fedora (`gstreamer1-plugin-openh264` comes from the fedora-cisco-openh264 repo; for `x264enc` instead, add RPM Fusion and `gstreamer1-plugins-ugly`):

```sh
sudo dnf install git gstreamer1 gstreamer1-plugins-base gstreamer1-plugins-bad-free \
    gstreamer1-plugin-openh264 pipewire-gstreamer python3-gobject-base android-tools
```

Arch, EndeavourOS, CachyOS:

```sh
sudo pacman -S git gstreamer gst-plugins-base-libs gst-plugins-bad-libs gst-plugins-bad \
    gst-plugin-pipewire python-gobject android-tools
```

On an X11 session (Mint Cinnamon, XFCE, MATE) also install the good plugins for `ximagesrc`: `gstreamer1.0-plugins-good` (apt), `gstreamer1-plugins-good` (dnf) or `gst-plugins-good` (pacman). Your desktop's portal backend is usually installed already; if not, see the list above.

Then the host:

```sh
sudo mkdir -p /opt/wacom
sudo chown "$USER": /opt/wacom
git clone https://github.com/zoomdbz/wacom-movinkpad-linux.git /opt/wacom
sudo ln -s /opt/wacom/bin/movinkpad-host /usr/local/bin/movinkpad-host
```

The launcher script follows its own symlink, so the package is found from `/usr/local/bin`. Nothing is installed with pip.

Check that everything is there. It names any missing package for your distribution:

```sh
movinkpad-host --check
```

Optional, a clickable launcher with an icon (user scope, no sudo):

```sh
install -Dm644 /opt/wacom/packaging/movinkpad-host.svg ~/.local/share/icons/hicolor/scalable/apps/movinkpad-host.svg
install -Dm644 /opt/wacom/packaging/movinkpad-host.desktop ~/.local/share/applications/movinkpad-host.desktop
```

The launcher opens a terminal because the passcode is typed there, never put on a command line. If your desktop ignores `Terminal=true`, edit `Exec=` in your copy to start your terminal with the command, for example `Exec=cosmic-term -e movinkpad-host`.

The icon is original artwork. The Wacom logo is a trademark and is not part of this project; to use it on your own machine, point `Icon=` in your copy of the launcher at a file you have.

## Permissions

The host never needs root and refuses to run as root. It needs to create virtual input devices, which means write access to `/dev/uinput`. Most desktop distributions already give the logged-in user that through a `uaccess` udev rule. Check:

```sh
getfacl /dev/uinput
```

If your user is not listed, add one scoped rule and reload. Do not make the device world-writable.

```sh
echo 'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"' | sudo tee /etc/udev/rules.d/70-uinput.rules
sudo udevadm control --reload && sudo udevadm trigger --name-match=uinput
```

If `/dev/uinput` does not exist: `sudo modprobe uinput`.

## Use

1. On the tablet, open Instant Pen Display mode and wait for the passcode screen. Note the tablet's IP address (its Wi-Fi settings or your router's client list show it).
2. Run `movinkpad-host`, or click the launcher. Add `--cable-attached` if the USB cable is plugged into the tablet.
3. Enter the tablet's address, pick the screen in the share dialog, then type the passcode shown on the tablet. The code changes every 30 seconds; type it right away.
4. Press Ctrl+C to stop. The virtual devices are removed.

### Example commands

Over Wi-Fi (the cable unplugged). Without `--ip` it asks for the address and offers the last one next time:

```sh
movinkpad-host
movinkpad-host --ip 192.168.1.50
```

Over the USB cable (90 frames per second by default; see below for the one-time setup). With the tablet plugged in and USB debugging on, plain `movinkpad-host` picks the cable by itself; `--usb` forces it:

```sh
movinkpad-host --usb
```

Over Wi-Fi with a cable plugged into the tablet (charging, or plugged into a PC without USB debugging). A plugged-in tablet listens on different ports, so tell the host the cable is there. The picture and pen still go over Wi-Fi:

```sh
movinkpad-host --ip 192.168.1.50 --cable-attached
```

If you forget it, the connection fails with "no greeting from the tablet" and the host suggests `--cable-attached`. The other way round, with no cable, leave it out.

On an X11 session (Mint Cinnamon, XFCE, MATE). The host picks the X11 source by itself; name the screen to send, or leave it out for the primary one:

```sh
movinkpad-host --usb --x11-screen HDMI-1
```

Tablet as its own extended screen: share a screen set to 2200 x 1440 in the dialog, and let the host turn it on and off with the session (`--output`, see below):

```sh
movinkpad-host --usb --output HDMI-A-1
```

Mirror a 16:9 monitor without stretching it (black bars top and bottom), and hide the mouse pointer so the pen tip is the pointer:

```sh
movinkpad-host --usb --fit letterbox --cursor hidden
```

First test, no desktop sharing: a test pattern checks pairing and video only:

```sh
movinkpad-host --source test
```

Something wrong: run the check, then the host with debug output:

```sh
movinkpad-host --check
movinkpad-host --usb -v
```

Screen names for `--output` and `--x11-screen` come from your desktop's own tool:

| Desktop | List the screens |
|---|---|
| COSMIC | `cosmic-randr list` |
| KDE Plasma | `kscreen-doctor -o` |
| Sway, Hyprland, other wlroots desktops | `wlr-randr` |
| X11 sessions | `xrandr --query` |
| GNOME | Settings, Displays (no `--output` on GNOME) |

### Over the USB cable

The cable is steadier and faster than Wi-Fi. `movinkpad-host --usb` sets it up: it finds the tablet with `adb`, forwards ports 50110, 54112 and 54836 from this PC to the same ports on the tablet, connects to `127.0.0.1`, and removes the forwards it made when it stops.

- Needs `adb` (Android platform-tools) on your PATH and **USB debugging** on the tablet (Settings, About tablet, tap Build number seven times, then Developer options, USB debugging). Accept the prompt on the tablet the first time.
- If adb says the device has no permissions, your user needs a udev rule for the tablet.
- `--usb` does not save `127.0.0.1` as the tablet address, so your Wi-Fi address stays.
- For Wi-Fi with the cable still plugged in (charging), add `--cable-attached`: while a cable is plugged in, the tablet only listens on the cable ports.
- Caveat: adb does not record who made a port forward. If adb stops answering while the host creates a forward, the host keeps it only if it can confirm the forward is there; otherwise it says so and leaves it (check with `adb forward --list`). If another adb tool creates the identical forward at that same moment, the host may remove that one at exit. Not seen in testing.

### Show the tablet screen only while in use

`--output NAME` (COSMIC, KDE, wlroots desktops and X11; not GNOME) turns that screen on before the share dialog and off when the session ends, with the tool in the table above, no root needed. It only turns off a screen it turned on itself. **Warning:** on a two-GPU setup (a forced virtual screen on the Intel iGPU while COSMIC renders on NVIDIA), switching that screen off and back on hung COSMIC's display settings and froze the desktop until a reboot (Pop!_OS 24.04, December 2026). Do not use `--output` with such a screen; leave it on. Not seen with a screen on the GPU that renders the desktop, but not tested there either. Example for a virtual tablet screen on HDMI-A-1: `movinkpad-host --usb --output HDMI-A-1`.

`movinkpad-host --help` lists the options. `--source test` sends a test pattern instead of your desktop, which is a quick check that video and pairing work.

The pen reaches the picture's edges about 0.8% inside its full range on the tablet we measured. `--edge-trim` corrects that (percent, pen only; default 0.8). If your pen is a bit low at the top and high at the bottom, raise it; if it overshoots the edges, lower it or use 0.

### Map the pen and touch to your screen

Each virtual device covers a whole output. Some compositors drop tablet input until the device is mapped to one. Without the mapping the host runs, the tablet shows your screen, and the cursor does not move.

On COSMIC (needed, see cosmic-comp issue 2687): add one entry per device to `~/.config/cosmic/com.system76.CosmicComp/v1/input_devices`. Back the file up first and merge into it; keep any entries already there. Get the output name from `cosmic-randr list`.

```
"MovinkPad Pen": (
    state: Enabled,
    map_to_output: Some("DP-2"),
),
"MovinkPad Touch": (
    state: Enabled,
    map_to_output: Some("DP-2"),
),
```

Replace `DP-2` with the output you share (`cosmic-randr list` shows the names). Connector names can change when you enable or disable a GPU, for example turning on the motherboard's integrated graphics: the kernel numbers connectors across all GPUs in the order the drivers load, so your monitor can move from `DP-2` to `DP-4`. After such a change, update `map_to_output` here (and anything else that names the old output). Both entries matter. Start the host first, since the devices exist only while a session runs. A restart of the host may be needed after the first edit.

On other desktops: GNOME and KDE map new tablets to a screen in their own settings (GNOME Settings, Wacom Tablet; KDE System Settings, Drawing Tablet). That has not been tested with this host.

The tablet screen is 2200 x 1440 (3:2). If the shared screen has another shape (a 16:9 monitor, say), `--fit fill` (the default) stretches it edge to edge, so shapes look about 14% narrower; pen and touch map one to one. `--fit letterbox` keeps the shape and adds black bars; pen positions are then mapped through the bars. An extended display at the tablet's own size needs no fitting.

## The tablet's own controls and known limits

These come from the tablet app (Instant Pen Display), not from this host. They were found on one MovinkPad 11 and are marked by how well they are checked.

**Sidebar** (Ctrl, Shift, Alt, Win or Cmd, Disconnect). It slides away 5 seconds after use.
- **Open it with any of the three pen side buttons.** Tested, works.
- **A swipe from the left edge does not work** (tested with the host ignoring fingers too). The app's touch layer takes every finger touch and the swipe never reaches the sidebar. The app has a "stylus only" mode that would let it through, but nothing in the app turns it on and the host cannot. Use the pen buttons.
- Android Back opens it too, per the app code. Not tested.

**Pen side buttons**
- The three switches arrive as buttons 2, 32 and 64, and each press is surrounded by a brief "pen out of range" report. The host ignores that flicker (0.12 s grace), so the cursor does not vanish.
- By default they also act as pen buttons on the PC (stylus buttons 1 to 3), so a press can open the sidebar and also click on your screen. Use `--side-buttons off` if you only want the sidebar.
- **The top button does nothing on the PC with libinput older than 1.26** (Pop!_OS 24.04 ships 1.25.0). The host sends it correctly as stylus button 3 (`BTN_STYLUS3`), but libinput 1.25 only passes the first two pen buttons on, so the desktop and apps (Krita included) never see it. Tested on Pop!_OS 24.04 with `xev`: the bottom and middle buttons arrive as X buttons 2 and 3; the top button arrives as nothing. A real three-button Wacom pen loses its top button the same way on this libinput. libinput 1.26 and newer pass it on (Ubuntu 26.04 ships 1.31.1), and XWayland 24.1 maps it to X button 8 (read in its source; not tested end to end). The fix is a newer OS, not a host change.

**Keyboard**
- The tablet has **no on-screen keyboard** in this mode. Use an on-screen keyboard on the PC and tap it with pen or finger. Not tested on COSMIC.
- The sidebar has Ctrl, Shift and Alt toggles. The app code sends them as keyboard messages. In a debug run where all three were toggled on and off several times, the host received no keyboard message on either socket (the same was reported for earlier runs). Found no evidence they reach this host, so the host does nothing with them. Use a PC keyboard or an on-screen keyboard for modifiers.

**Finger touch**
- Up to 10 fingers are forwarded to the PC as a virtual touchscreen. Single taps and multi-finger touch work: a two-finger rotate turns the canvas in Krita (tested December 2026 on COSMIC). What a gesture does is up to your desktop and apps, not this host. The app's own pinch-zoom and pan code is switched off in this build.

**Tablet power and sleep**
- Pressing the tablet's own power button, or letting its screen time out, pauses the app and ends the session. Start the host again and enter a new passcode. Keep the tablet awake while you work.

**Rotation and size**
- The host sends a fixed landscape picture (2200 x 1440 here). When the tablet rotates, the app crops the picture instead of resizing it, and the host is not told. Lock the tablet to landscape.
- The picture adapts to any shared screen size, so 1080p and 2K both work.

**Screen and mapping**
- The share dialog picks one monitor and the tablet shows that monitor. For an extended desktop, share a monitor output set to the tablet's size (2200 x 1440) that you use as its own screen.
- The pen and touch must be mapped to that monitor in your desktop settings (see the COSMIC section).
- The pen edge is trimmed 0.8 percent by default (`--edge-trim`) because the tablet reports a slightly inset range. This was measured on one tablet.

**Network**
- Wi-Fi works anywhere on the same network, so you can use it around the house. A weak signal means stutter. The link is not encrypted; use a network you trust.

**Video encoders**
- `--encoder auto` tries NVIDIA, then x264, then OpenH264, and skips any that exists but fails a short test encode.

## Troubleshooting

| Message | Cause |
|---|---|
| no greeting from the tablet on control port ... | Wrong pair of ports for the link. Try the other setting of `--cable-attached`. Also check Instant Pen Display mode is open on the tablet |
| the tablet rejected the code | The code rotates every 30 seconds and the tablet accepts the current and the previous one only |
| the tablet did not start the handshake | Restart Instant Pen Display mode on the tablet, then run the host again |
| no access to /dev/uinput | See Permissions |
| the portal did not report the screen size | Pass `--source-size WxH`, the size of the screen you shared |

## Security

The tablet's protocol has no encryption and no authentication. The passcode and the picture of your screen cross the network in clear. Use it only with a tablet you own, on a network you control, and only with an address you typed yourself. The host never scans the network, talks only to that address, treats every length from the tablet as untrusted and closes the session on a request it cannot answer.

## Tests

```sh
cd /opt/wacom && python3 -m unittest discover -s tests -t . -v
```

The suite runs against a fake tablet and needs no hardware. The encoder test is skipped when GStreamer or an encoder is missing. `tools/probe_video.py` is the original prototype; it needs `tools/vid/test.h264` from `tools/make_test_stream.sh`.

## Clean room

Nothing from the vendor app (code, assets, keys, packages, decompiled text) belongs in this repository. Observations live in `docs/`, our own code in `movinkpad_host/`. Contributions must follow the same rule.

## License

MIT, see [LICENSE](LICENSE).
