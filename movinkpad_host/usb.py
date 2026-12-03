"""USB cable link: forward the tablet's ports to this PC with adb (needs USB debugging on the tablet).

The tablet names its data port in CONNECT_PORT and the host checks it, so every local port
must equal the tablet's port. The device is picked by model and addressed by adb's transport
id, so its serial number is never read into a message or log.
"""

import glob
import logging
import os
import shutil
import subprocess

log = logging.getLogger(__name__)

MODEL = "DTHA116"   # the MovinkPad 11 as adb reports it
USB_ID = ("056a", "040b")   # the MovinkPad 11 with USB debugging on, as seen on one tablet
TIMEOUT = 10        # adb can hang on a device that is waiting for the debugging prompt


class UsbError(Exception):
    pass


class AdbTimeout(UsbError):
    """adb did not answer: the command may or may not have taken effect."""


class NoAccess(UsbError):
    """adb sees a USB device but says this user may not open it."""


def _adb(*args):
    adb = shutil.which("adb")
    if not adb:
        raise UsbError("adb not found. Install Android platform-tools and put adb on your PATH (see the README).")
    try:
        r = subprocess.run([adb, *args], capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise AdbTimeout("adb did not answer within %d s. Check the tablet screen for a USB debugging prompt." % TIMEOUT)
    if r.returncode != 0:
        # adb's own text can carry the serial number, so it is not repeated here
        raise UsbError("adb %s failed (exit %d)" % (" ".join(a for a in args if not a.isdigit()), r.returncode))
    return r.stdout


def find_transport(listing):
    """(transport id, serial) of the one MovinkPad in `adb devices -l` output. The serial stays in memory only."""
    found, waiting, no_access = [], 0, 0
    for line in listing.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 2:
            continue
        on_usb = any(f.startswith("usb:") for f in fields)
        if fields[1] == "unauthorized" and on_usb:   # such lines carry no model, so count any on USB
            waiting += 1
        if fields[1:3] == ["no", "permissions"] and on_usb:
            no_access += 1
        if fields[1] != "device" or "model:" + MODEL not in fields or not on_usb:
            continue   # wrong state, another model, or adb over Wi-Fi (no usb: field)
        tid = next((f.split(":", 1)[1] for f in fields if f.startswith("transport_id:")), "")
        if tid.isdigit():
            found.append((tid, fields[0]))
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        raise UsbError("more than one MovinkPad on USB. Unplug all but one.")
    if no_access:
        raise NoAccess("a USB device is there but this user may not open it. Add a udev rule for the tablet (see the README).")
    if waiting:
        raise UsbError("a USB device is waiting for you to allow USB debugging. Accept the prompt on the tablet.")
    raise UsbError("no MovinkPad found over USB. Plug in the cable and turn on USB debugging (see the README).")


def _tablet_node_open():
    """True if a MovinkPad USB device node is open to this user, so adb's "no permissions" is out of date."""
    for vendor in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        dev = os.path.dirname(vendor)
        try:
            ids = tuple(open(os.path.join(dev, f)).read().strip() for f in ("idVendor", "idProduct"))
            node = "/dev/bus/usb/%03d/%03d" % tuple(int(open(os.path.join(dev, f)).read()) for f in ("busnum", "devnum"))
        except (OSError, ValueError):
            continue
        if ids == USB_ID and os.access(node, os.R_OK | os.W_OK):
            return True
    return False


def _transport():
    """find_transport on a fresh listing; restarts adb once if it reports no access."""
    try:
        return find_transport(_adb("devices", "-l"))
    except NoAccess:   # after a replug adb can keep an old "no permissions" until it restarts
        if not _tablet_node_open():
            raise   # a real access problem, or another device: a restart would only drop other adb users
        log.info("restarting adb: it reports no access to the tablet, but this user can open it (this drops other adb connections)")
        _adb("kill-server")
        return find_transport(_adb("devices", "-l"))


def detect():
    """True if one MovinkPad is on USB with debugging allowed; otherwise logs why not and returns False."""
    try:
        _transport()
        return True
    except UsbError as e:
        log.info("not using USB: %s", e)
        return False


def _forwarded(listing, spec):
    """How `spec` (tcp:PORT) is forwarded now: None, or (serial, remote side)."""
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[1] == spec:
            return fields[0], fields[2]
    return None


class Forwards:
    """Forwards each port to the same port on the tablet; close() removes only the ones it made."""

    def __init__(self, ports):
        self.ports, self._tid, self._serial, self._made = ports, None, None, []

    def open(self):
        self._tid, self._serial = _transport()
        existing = _adb("forward", "--list")
        try:
            for port in self.ports:
                spec = "tcp:%d" % port
                now = _forwarded(existing, spec)
                if now == (self._serial, spec):
                    continue   # already in place to this tablet (an earlier run or by hand): use it, leave it
                if now is not None:
                    raise UsbError("local port %d is already forwarded elsewhere by adb" % port)
                self._made.append(spec)   # before the call: a stop right after it must still remove it (removing a missing one is harmless)
                try:
                    _adb("-t", self._tid, "forward", "--no-rebind", spec, spec)
                except AdbTimeout:
                    try:   # it may have been made before the timeout: keep it only if it is confirmed there
                        mine = _forwarded(_adb("forward", "--list"), spec) == (self._serial, spec)
                    except UsbError:
                        self._made.pop()   # unconfirmed: never claim it
                        raise UsbError("adb did not answer while forwarding port %d, and the forward could not be checked. Check with: adb forward --list" % port)
                    if not mine:
                        self._made.pop()
                    raise UsbError("adb did not answer while forwarding port %d" % port)
                except UsbError:
                    self._made.pop()   # adb refused, so it made nothing: a matching forward belongs to someone else
                    raise UsbError("could not forward port %d. Is another program using it?" % port)
        except BaseException:
            try:
                self.close()
            except UsbError as e:
                log.warning("%s", e)
            raise

    def close(self):
        """Remove the forwards this run made. Raises UsbError naming any it could not confirm gone; they stay owned."""
        if not self._made:
            return
        hint = "Check with: adb forward --list"
        try:
            now = _adb("forward", "--list")
        except UsbError:
            raise UsbError("could not check the USB port forwards (%s). %s" % (", ".join(self._made), hint))
        left = []
        for spec in self._made:
            if _forwarded(now, spec) != (self._serial, spec):
                continue   # gone, or rebound by another adb client since: not ours to remove
            try:
                _adb("-t", self._tid, "forward", "--remove", spec)
            except UsbError:
                left.append(spec)
        self._made = left
        if left:
            raise UsbError("could not remove the USB port forwards (%s). %s" % (", ".join(left), hint))
