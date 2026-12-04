"""movinkpad-host --check: test each part the host needs on this computer, and name the packages to install.

Package names were checked on 2026-12-04 against each distribution's own file lists: Debian/Ubuntu with dpkg and
apt on Ubuntu 24.04, Arch with archlinux.org's package file lists, Fedora 44 with mdapi.fedoraproject.org.
"""

import os
import re
import shutil
import subprocess
import sys

from . import display, video

PACKAGES = {   # part: (Debian and Ubuntu, Fedora, Arch)
    "gstreamer": ("gstreamer1.0-tools", "gstreamer1", "gstreamer"),
    "base": ("gstreamer1.0-plugins-base", "gstreamer1-plugins-base", "gst-plugins-base-libs"),
    "pipewire": ("gstreamer1.0-pipewire", "pipewire-gstreamer", "gst-plugin-pipewire"),
    "bad": ("gstreamer1.0-plugins-bad", "gstreamer1-plugins-bad-free", "gst-plugins-bad-libs"),
    "openh264": ("gstreamer1.0-plugins-bad", "gstreamer1-plugin-openh264", "gst-plugins-bad"),
    "x264": ("gstreamer1.0-plugins-ugly", "gstreamer1-plugins-ugly", "gst-plugins-ugly"),   # Fedora: from RPM Fusion
    "gobject": ("python3-gi", "python3-gobject-base", "python-gobject"),
    "good": ("gstreamer1.0-plugins-good", "gstreamer1-plugins-good", "gst-plugins-good"),   # ximagesrc, for --source x11
    "adb": ("adb", "android-tools", "android-tools"),
    "libinput": ("libinput-tools", "libinput-utils", "libinput-tools"),   # Fedora name not verified
}
FAMILIES = ("debian", "fedora", "arch")
INSTALL = {"debian": "sudo apt install", "fedora": "sudo dnf install", "arch": "sudo pacman -S"}
ELEMENTS = {   # GStreamer elements in the pipeline, and the part that ships them
    "videorate": "base", "videoscale": "base", "videoconvert": "base", "videotestsrc": "base",
    "h264parse": "bad", "pipewiresrc": "pipewire",
}
PORTAL_BACKENDS = ("xdg-desktop-portal-gnome (GNOME), xdg-desktop-portal-kde (KDE), xdg-desktop-portal-wlr (Sway and other "
                   "wlroots desktops), xdg-desktop-portal-hyprland (Hyprland), xdg-desktop-portal-cosmic (COSMIC)")
LIBINPUT_PEN_BUTTON = (1, 26)   # the top pen button needs libinput 1.26 or newer


def family(os_release="/etc/os-release"):
    """debian, fedora or arch from /etc/os-release (ID and ID_LIKE), or None for anything else."""
    try:
        with open(os_release) as f:
            fields = dict(line.rstrip("\n").split("=", 1) for line in f if "=" in line)
    except OSError:
        return None
    ids = " ".join(fields.get(k, "").strip('"') for k in ("ID", "ID_LIKE")).split()
    for fam, names in (("debian", ("debian", "ubuntu")), ("fedora", ("fedora", "rhel")), ("arch", ("arch",))):
        if any(n in ids for n in names):
            return fam
    return None


def install_lines(parts, fam):
    """The command(s) that install the packages for these parts: one for a known family, all three otherwise."""
    if not parts:
        return []
    fams = (fam,) if fam else FAMILIES
    lines = []
    for f in fams:
        names = sorted({PACKAGES[p][FAMILIES.index(f)] for p in parts})
        lines.append("%s%s %s" % ("" if fam else f + ": ", INSTALL[f], " ".join(names)))
    if "x264" in parts and "fedora" in fams:
        lines.append("(Fedora: gstreamer1-plugins-ugly comes from RPM Fusion; openh264 from the fedora-cisco-openh264 repo)")
    return lines


def _version(text):
    m = re.search(r"(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def _portal_screencast():
    """(True, version) if the desktop portal answers for ScreenCast, else (False, reason)."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
    except (ImportError, ValueError):
        return False, "PyGObject is missing, so the portal could not be asked"
    try:
        conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = conn.call_sync("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.DBus.Properties",
                               "Get", GLib.Variant("(ss)", ("org.freedesktop.portal.ScreenCast", "version")),
                               GLib.VariantType("(v)"), 0, 5000, None)
        return True, reply.unpack()[0]
    except Exception as e:   # GLib.Error: no portal, no ScreenCast interface, or no session bus
        return False, str(e).split(":")[-1].strip()[:120]


def _run(args):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        return r.stdout + r.stderr
    except (subprocess.TimeoutExpired, OSError):
        return ""


def checks():
    """Each check: (status, text, part or parts to install). status is ok, fail (needed) or note (only for some features)."""
    out = []
    session = os.environ.get("XDG_SESSION_TYPE", "unknown")
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "unknown")
    out.append(("ok" if session == "wayland" else "note",
                "session: %s, desktop: %s%s" % (session, desktop, "" if session == "wayland" else
                " (X11: send the screen with --source x11)"), None))
    tools = all(shutil.which(t) for t in ("gst-launch-1.0", "gst-inspect-1.0"))
    out.append(("ok" if tools else "fail", "GStreamer command line tools (gst-launch-1.0, gst-inspect-1.0)", None if tools else "gstreamer"))
    x11 = session == "x11"
    portal_only = "note" if x11 else "fail"   # on X11 --source x11 needs neither pipewiresrc nor PyGObject
    if tools:
        for element, part in ELEMENTS.items():
            have = video._element_exists(element)
            miss = portal_only if element == "pipewiresrc" else "fail"
            out.append(("ok" if have else miss, "GStreamer element %s%s" % (element, " (only for the portal source)" if x11 and element == "pipewiresrc" else ""),
                        None if have else part))
        try:
            out.append(("ok", "H.264 encoder: %s (tested by encoding at the tablet's size)" % video.find_encoder("auto", (2200, 1440)), None))
        except video.VideoError:
            out.append(("fail", "H.264 encoder: none works (needs x264enc, openh264enc or the NVIDIA encoder)", ("x264", "openh264")))
    try:
        import gi   # noqa: F401
        out.append(("ok", "PyGObject (for the screen share dialog)", None))
    except ImportError:
        out.append((portal_only, "PyGObject (for the screen share dialog%s)" % (", only for the portal source" if x11 else ""), "gobject"))
    ok, info = _portal_screencast()
    out.append(("ok", "desktop portal: ScreenCast version %s" % info, None) if ok else
               ("note" if x11 else "fail", "desktop portal: no ScreenCast (%s). %s" % (info, "On X11, use --source x11 instead." if x11 else
                "Install xdg-desktop-portal and the backend for your desktop: " + PORTAL_BACKENDS), None))
    if x11 and tools:
        have = video._element_exists("ximagesrc")
        out.append(("ok" if have else "fail", "GStreamer element ximagesrc (for --source x11)", None if have else "good"))
    if not os.path.exists("/dev/uinput"):
        out.append(("fail", "/dev/uinput is missing: sudo modprobe uinput", None))
    else:
        writable = os.access("/dev/uinput", os.W_OK)
        out.append(("ok" if writable else "fail", "/dev/uinput is %swritable for this user%s" % (
            "" if writable else "not ", "" if writable else " (see Permissions in the README)"), None))
    have_adb = bool(shutil.which("adb"))
    out.append(("ok" if have_adb else "note", "adb (only for --usb, the cable link)", None if have_adb else "adb"))
    lib = _version(_run(["libinput", "--version"])) if shutil.which("libinput") else None
    if lib is None:
        out.append(("note", "libinput version unknown (the top pen button needs 1.26 or newer; the libinput command shows it)", "libinput"))
    else:
        good = lib >= LIBINPUT_PEN_BUTTON
        out.append(("ok" if good else "note", "libinput %d.%d%s" % (*lib, "" if good else ": the top pen button needs 1.26 or newer; everything else works"), None))
    try:
        backend = display.pick()
        out.append(("ok", "--output (turn a screen on for the session): %s with %s" % (backend, display.BACKENDS[backend][0]), None))
    except display.DisplayError as e:
        out.append(("note", "--output (turn a screen on for the session): %s" % e, None))
    return out


def run():
    """Print the report. Exit code 0 when everything needed for a Wi-Fi session is there, 1 otherwise."""
    results = checks()
    marks = {"ok": "[ ok ]", "fail": "[FAIL]", "note": "[note]"}
    for status, text, _ in results:
        print(marks[status], text)
    fam = family()
    parts = lambda want: [p for status, _, part in results if status == want and part
                          for p in (part if isinstance(part, tuple) else (part,))]
    needed, optional = parts("fail"), parts("note")
    if needed:
        print("\nTo install what is missing:")
        for line in install_lines(needed, fam):
            print("  " + line)
    if optional:
        print("\nOptional, for the features marked [note]:")
        for line in install_lines(optional, fam):
            print("  " + line)
    if fam is None:
        print("\n(Your distribution was not recognised from /etc/os-release, so all three package families are shown.)")
    failed = any(status == "fail" for status, _, _ in results)
    print("\n" + ("Something needed is missing (see [FAIL] above)." if failed else "Everything needed for a Wi-Fi session is here."))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
