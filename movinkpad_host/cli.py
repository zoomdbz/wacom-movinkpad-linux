"""Command line: movinkpad-host. Reads the tablet address and the passcode from the terminal."""

import argparse
import asyncio
import getpass
import ipaddress
import logging
import os
import signal
import sys
import tempfile

from . import __version__, check, display, protocol, session, usb, video
from .pen import Devices, Mapper

CANVAS = (2200, 1440)   # the tablet's own screen size; the tablet dictates it in the handshake
CLEARTEXT_WARNING = ("Note: the tablet protocol has no encryption and no authentication. The passcode and the picture of your screen "
                     "cross the network in clear. Use a network you trust, and only an address you typed yourself.")


def config_dir():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "movinkpad-host")


def read_last_ip():
    try:
        with open(os.path.join(config_dir(), "last-ip")) as f:
            return str(ipaddress.ip_address(f.read().strip()))
    except (OSError, ValueError):
        return None


def save_last_ip(ip):
    os.makedirs(config_dir(), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=config_dir(), prefix="last-ip.")   # unique name, mode 0600
    try:
        with os.fdopen(fd, "w") as f:
            f.write(ip + "\n")
        os.replace(tmp, os.path.join(config_dir(), "last-ip"))   # replaces a symlink itself, never follows it
    except BaseException:
        os.unlink(tmp)
        raise


def bitrate(text):
    value = int(text)
    if not 500 <= value <= 100000:
        raise argparse.ArgumentTypeError("must be 500 to 100000")
    return value


def edge_trim(text):
    value = float(text)
    if not 0 <= value < 50:   # also rejects nan
        raise argparse.ArgumentTypeError("must be from 0 up to (not including) 50")
    return value


def parse_args(argv):
    ap = argparse.ArgumentParser(prog="movinkpad-host", description="Use a Wacom MovinkPad as a pen display (Instant Pen Display mode).")
    ap.add_argument("--ip", help="tablet IP address (asked for if missing)")
    ap.add_argument("--usb", action="store_true", help="connect over the USB cable: forwards the tablet's ports with adb (needs USB debugging on the tablet); picked by itself when the tablet is on USB and no --ip is given")
    ap.add_argument("--output", metavar="NAME", help="screen to turn on for the session and off after it, e.g. HDMI-A-1 (COSMIC, KDE, wlroots desktops, X11; not GNOME)")
    ap.add_argument("--cable-attached", action="store_true", help="the USB cable is plugged into the tablet (it then listens on a different port pair)")
    ap.add_argument("--source", choices=("portal", "x11", "test"), help="screen to send: your desktop through the portal (Wayland), straight from the X server (X11 sessions), or a test pattern (default: x11 on an X11 session, else portal)")
    ap.add_argument("--x11-screen", metavar="NAME", help="with --source x11: the screen to send, e.g. HDMI-1 (default: the primary screen)")
    ap.add_argument("--source-size", metavar="WxH", help="size of the shared screen if the portal does not report it")
    ap.add_argument("--fit", choices=("fill", "letterbox"), default="fill", help="fill: stretch the screen to the tablet edge to edge (default); letterbox: keep its shape, add black bars")
    ap.add_argument("--encoder", choices=("auto",) + video.ENCODER_ORDER, default="auto")
    ap.add_argument("--bitrate", type=bitrate, default=10000, metavar="KBPS", help="video bitrate in kbit/s, 500 to 100000 (default 10000)")
    ap.add_argument("--edge-trim", type=edge_trim, default=0.8, metavar="PERCENT", help="pen only: the picture ends this many percent inside the pen range at each edge (default 0.8, 0 to turn off)")
    ap.add_argument("--fps", type=int, choices=(15, 20, 30, 60, 90), help="frames per second sent to the tablet (default 90 over USB, 60 over Wi-Fi; set the tablet screen to 90 Hz for 90)")
    ap.add_argument("--cursor", choices=("embedded", "hidden"), default="embedded", help="embedded: draw the mouse pointer into the picture (default); hidden: leave it out, the pen tip is the pointer")
    ap.add_argument("--side-buttons", choices=("forward", "off"), default="forward", help="forward: the pen side switches also click on the PC (default); off: they only drive the tablet's own sidebar")
    ap.add_argument("--no-pair", action="store_true", help="skip the passcode step (only for a link that is already trusted)")
    ap.add_argument("--check", action="store_true", help="test what this computer has for the host and name the packages to install, then exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--version", action="version", version="movinkpad-host " + __version__)
    return ap.parse_args(argv)


def ask_ip(given):
    if given:
        return str(ipaddress.ip_address(given))
    last = read_last_ip()
    answer = input("Tablet IP address%s: " % (" [%s]" % last if last else "")).strip() or last or ""
    return str(ipaddress.ip_address(answer))


def parse_size(text):
    w, h = text.lower().split("x")
    if not (0 < int(w) <= 16384 and 0 < int(h) <= 16384):
        raise ValueError(text)
    return int(w), int(h)


def ask_code():
    text = getpass.getpass("Passcode shown on the tablet: ")
    if not (text.isdigit() and len(text) <= 9):
        raise ValueError("the passcode is digits only")
    return int(text)


def open_devices(pen_mapper, touch_mapper, side_buttons):
    try:
        return Devices(pen_mapper, touch_mapper, side_buttons == "forward")
    except PermissionError:
        raise session.SessionError("no access to /dev/uinput. See 'Permissions' in the README (a udev rule for your user).")
    except FileNotFoundError:
        raise session.SessionError("/dev/uinput is missing. Load the module: sudo modprobe uinput")


def default_source(env=None):
    """x11 on an X11 session (no portal capture needed), portal everywhere else."""
    return "x11" if (os.environ if env is None else env).get("XDG_SESSION_TYPE") == "x11" else "portal"


async def amain(args, ip, code, source_size, pipewire, x11_area=None):
    for sig in (signal.SIGTERM, signal.SIGINT):   # cancel, so the finally below runs (asyncio.run did this for Ctrl+C)
        asyncio.get_running_loop().add_signal_handler(sig, asyncio.current_task().cancel)
    # debug: kill -USR1 <pid> prints where every task waits, to find a stuck shutdown
    asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, lambda: [t.print_stack(file=sys.stderr) for t in asyncio.all_tasks()])
    ports = session.CABLE_PORTS if args.cable_attached or args.usb else session.WIFI_PORTS
    logging.info("source %dx%d, tablet canvas %dx%d", *source_size, *CANVAS)
    fd, node = pipewire if pipewire else (None, None)
    pipeline = video.pipeline_args(args.source, CANVAS, args.bitrate, video.find_encoder(args.encoder, CANVAS), fd, node, source_size, args.fit, args.fps,
                                   x11_area, args.cursor)
    feed = video.VideoFeed(pipeline, pass_fds=[fd] if fd is not None else [])
    # pen positions follow the picture: identical to the tablet when it is stretched, shifted by the bars when letterboxed
    shape = source_size if args.fit == "letterbox" else CANVAS
    devices = open_devices(Mapper(shape, CANVAS, trim=args.edge_trim / 100), Mapper(shape, CANVAS), args.side_buttons)
    try:
        await feed.start()   # the encoder warms up while we pair
        await session.Session(ip, feed, ports=ports, code=code, canvas=CANVAS,
                              on_stylus=devices.stylus, on_touch=devices.contacts).run()
    finally:
        try:
            try:
                devices.release_all()   # let go of any held pen tool or finger before the devices go away
            finally:
                devices.close()
        finally:
            await feed.stop()


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    if os.geteuid() == 0:
        sys.exit("Do not run this as root. Give your user access to /dev/uinput instead (see the README).")
    if args.check:
        sys.exit(check.run())
    print(CLEARTEXT_WARNING, file=sys.stderr)
    # until asyncio takes over SIGTERM, make it unwind through the finally below (forwards, screen)
    stop = lambda *_: sys.exit("Stopped.")
    signal.signal(signal.SIGTERM, stop)
    cast = forwards = None
    turned_on = []
    try:
        if not (args.usb or args.ip or args.cable_attached):
            args.usb = usb.detect()
        # measured December 2026: 90 holds over USB at 10 Mbit/s; Wi-Fi decodes slower on the tablet
        args.fps = args.fps or (90 if args.usb else 60)
        print("Link: %s, %d frames per second." % ("USB cable" if args.usb else "Wi-Fi", args.fps), file=sys.stderr)
        if args.usb:
            if args.ip:
                raise ValueError("--usb and --ip do not go together: --usb always talks to the tablet through adb on this PC")
            forwards = usb.Forwards((session.PAIRING_PORT,) + session.CABLE_PORTS)
            forwards.open()
            ip = "127.0.0.1"
        else:
            ip = ask_ip(args.ip)
        if args.output:
            display.enable(args.output, on_change=lambda: turned_on.append(args.output))
        args.source = args.source or default_source()
        print("Screen source: %s." % args.source, file=sys.stderr)
        source_size = parse_size(args.source_size) if args.source_size else None
        pipewire = x11_area = None
        if args.source == "test":
            source_size = video.TEST_SOURCE_SIZE
        elif args.source == "x11":
            x11_area = display.x11_area(args.x11_screen)
            source_size = x11_area[2:]
        else:
            from . import portal   # imported late: PyGObject is needed only for this source
            print("Choose the screen to share in the dialog that opens.", file=sys.stderr)
            cast = portal.open_screencast(cursor=args.cursor)
            pipewire, source_size = (cast.fd, cast.node), source_size or cast.size
            if source_size is None:
                sys.exit("The portal did not report the screen size. Pass --source-size WxH.")
        code = None if args.no_pair else ask_code()
        if not args.usb:   # 127.0.0.1 must not replace the saved Wi-Fi address
            save_last_ip(ip)
        # not asyncio.run: at exit it waits with no limit for every leftover task, and one stuck task once hung a stop
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(amain(args, ip, code, source_size, pipewire, x11_area))
        finally:
            loop.close()
    except session.Disconnected as e:
        print("Disconnected: %s." % e)
    except (KeyboardInterrupt, asyncio.CancelledError, EOFError):
        print("Stopped.")
    except ValueError as e:
        sys.exit("Bad input: %s" % e)
    except (session.SessionError, protocol.ProtocolError, video.VideoError, usb.UsbError, display.DisplayError, OSError) as e:
        sys.exit("Error: %s" % e)
    except Exception as e:
        if type(e).__name__ == "PortalError":
            sys.exit("Error: %s" % e)
        raise
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)   # a second stop must not cut cleanup short; each step has a timeout
        try:
            if cast:
                cast.close()
        finally:
            try:
                for name in turned_on:   # only a screen this run turned on, after the capture is closed
                    try:
                        display.disable(name)
                    except display.DisplayError as e:
                        print("Could not turn off %s: %s" % (name, e), file=sys.stderr)
            finally:
                if forwards:
                    try:
                        forwards.close()
                    except usb.UsbError as e:
                        print("Warning: %s" % e, file=sys.stderr)
