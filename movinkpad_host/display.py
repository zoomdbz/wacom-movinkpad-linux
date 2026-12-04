"""Turn a screen on for a session and off after it (no root needed).

Meant for the tablet's own virtual screen, so it only shows in the display settings while
the tablet is in use. One backend per desktop, picked from the session:

  COSMIC          cosmic-randr list / enable NAME / disable NAME
  KDE Plasma      kscreen-doctor --json / output.NAME.enable / output.NAME.disable
  wlroots         wlr-randr --json / --output NAME --on / --off  (Sway, Hyprland, river, Wayfire)
  X11 sessions    xrandr --query / --output NAME --auto / --off

Formats come from each tool's source: libkscreen src/configserializer.cpp ("outputs", "name", "enabled"),
wlr-randr main.c print_state_json ("name", "enabled"). Only COSMIC is tested on a real desktop.
GNOME has no command line tool for this, so --output is not offered there.
"""

import json
import os
import re
import shutil
import subprocess
import time

TIMEOUT = 10
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class DisplayError(Exception):
    pass


def _cosmic(listing):
    """{name: enabled} from `cosmic-randr list` (colored)."""
    out = {}
    for line in ANSI.sub("", listing).splitlines():
        if line and not line[0].isspace() and ("(enabled)" in line or "(disabled)" in line):
            out[line.split(" ", 1)[0]] = "(enabled)" in line
    return out


def _kscreen(listing):
    """{name: enabled} from `kscreen-doctor --json`. An output without "enabled" cannot be switched off (no Disable capability)."""
    return {o["name"]: o.get("enabled") for o in json.loads(listing).get("outputs", [])}


def _wlr(listing):
    """{name: enabled} from `wlr-randr --json`."""
    return {o["name"]: o["enabled"] for o in json.loads(listing)}


XRANDR_LINE = re.compile(r"^(\S+) (connected|disconnected)(?: primary)?( \d+x\d+\+\d+\+\d+)?")


def _xrandr(listing):
    """{name: enabled} from `xrandr --query`: a screen in use has its geometry (WxH+X+Y) after "connected"."""
    out = {}
    for line in listing.splitlines():
        m = XRANDR_LINE.match(line)
        if m:
            out[m.group(1)] = m.group(3) is not None
    return out


XRANDR_GEOMETRY = re.compile(r"^(\S+) connected( primary)? (\d+)x(\d+)\+(\d+)\+(\d+)")


def _xrandr_areas(listing):
    """{name: (x, y, w, h)} of the screens in use, and the primary one's name (or None), from `xrandr --query`."""
    areas, primary = {}, None
    for line in listing.splitlines():
        m = XRANDR_GEOMETRY.match(line)
        if m:
            w, h, x, y = (int(v) for v in m.group(3, 4, 5, 6))
            areas[m.group(1)] = (x, y, w, h)
            primary = primary or (m.group(1) if m.group(2) else None)
    return areas, primary


def x11_area(name=None):
    """(x, y, w, h) of screen `name` on the X11 desktop; with no name the primary screen, else the first one in use."""
    if not shutil.which("xrandr"):
        raise DisplayError("--source x11 needs xrandr to find the screen (x11-xserver-utils, xorg-x11-server-utils or xorg-xrandr)")
    areas, primary = _xrandr_areas(_run("X11", ["--query"]))
    if not areas:
        raise DisplayError("xrandr shows no screen in use")
    pick_name = name or primary or next(iter(areas))
    if pick_name not in areas:
        raise DisplayError("no screen named %s in use; xrandr shows: %s" % (pick_name, ", ".join(areas)))
    return areas[pick_name]


BACKENDS = {   # name: (tool, list args, parser, on args, off args)
    "COSMIC": ("cosmic-randr", ["list"], _cosmic, lambda n: ["enable", n], lambda n: ["disable", n]),
    "KDE": ("kscreen-doctor", ["--json"], _kscreen, lambda n: ["output.%s.enable" % n], lambda n: ["output.%s.disable" % n]),
    "wlroots": ("wlr-randr", ["--json"], _wlr, lambda n: ["--output", n, "--on"], lambda n: ["--output", n, "--off"]),
    "X11": ("xrandr", ["--query"], _xrandr, lambda n: ["--output", n, "--auto"], lambda n: ["--output", n, "--off"]),
}


def pick(env=None, which=shutil.which):
    """The backend for this session, or DisplayError saying why there is none."""
    env = os.environ if env is None else env
    desktop = env.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    if env.get("XDG_SESSION_TYPE") == "x11":
        name = "X11"
    elif "COSMIC" in desktop:
        name = "COSMIC"
    elif "KDE" in desktop:
        name = "KDE"
    elif "GNOME" in desktop:
        raise DisplayError("--output is not available on GNOME (it has no command line tool for it). Turn the screen on in Settings instead.")
    else:
        name = "wlroots"   # Sway, Hyprland, river, Wayfire and others with wlr-output-management
    if not which(BACKENDS[name][0]):
        raise DisplayError("--output on %s needs %s, which was not found." % (name, BACKENDS[name][0]))
    return name


def _run(backend, args):
    tool = shutil.which(BACKENDS[backend][0]) or BACKENDS[backend][0]
    try:
        r = subprocess.run([tool, *args], capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise DisplayError("%s %s did not answer within %d s" % (BACKENDS[backend][0], args[0], TIMEOUT))
    except OSError as e:
        raise DisplayError("%s could not run: %s" % (BACKENDS[backend][0], e))
    if r.returncode != 0:
        raise DisplayError("%s %s failed: %s" % (BACKENDS[backend][0], " ".join(args), r.stderr.strip()[:200]))
    return r.stdout


def _state(backend, name):
    """True if on, False if off, None if absent (or, on KDE, not switchable)."""
    tool, list_args, parse = BACKENDS[backend][:3]
    try:
        return parse(_run(backend, list_args)).get(name)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise DisplayError("could not read the screen list from %s: %s" % (tool, e))


def enable(name, on_change=lambda: None, wait=TIMEOUT, backend=None):
    """Turn `name` on if it is off. on_change runs just before the switch, so a caller can undo even a half-done enable.
    Returns the backend used, for disable()."""
    backend = backend or pick()
    now = _state(backend, name)
    if now is None:
        raise DisplayError("there is no screen named %s that %s can switch.%s" % (name, BACKENDS[backend][0],
                           " For the tablet screen, run apply.sh first (see the README)." if backend == "COSMIC" else ""))
    if now:
        return backend   # already on: not ours to turn off later
    on_change()
    _run(backend, BACKENDS[backend][3](name))
    end = time.monotonic() + wait
    while not _state(backend, name):   # the share dialog lists only enabled screens
        if time.monotonic() > end:
            raise DisplayError("%s did not turn on within %d s" % (name, wait))
        time.sleep(0.2)
    return backend


def disable(name, backend=None):
    backend = backend or pick()
    if _state(backend, name):
        _run(backend, BACKENDS[backend][4](name))
