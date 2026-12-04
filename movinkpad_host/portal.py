"""Screen capture permission through the desktop portal (xdg-desktop-portal ScreenCast).

Needs PyGObject (Debian: python3-gi). The portal shows the user a share dialog.
The returned object must stay alive while the stream runs: closing it ends the capture.
"""

import os
import secrets
import time


class PortalError(Exception):
    pass


class ScreenCast:
    def __init__(self, conn, session, fd, node, size):
        self._conn, self._session = conn, session
        self.fd, self.node, self.size = fd, node, size   # size is (w, h) or None if the portal did not say

    def close(self):
        if self._session:
            try:
                self._conn.call_sync("org.freedesktop.portal.Desktop", self._session, "org.freedesktop.portal.Session",
                                     "Close", None, None, 0, 2000, None)
            except Exception:
                pass
            self._session = None
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def open_screencast(timeout=120.0, cursor="embedded"):
    """cursor: "embedded" draws the pointer into the video; "hidden" leaves it out (the pen tip is the pointer)."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
    except (ImportError, ValueError):
        raise PortalError("screen capture needs PyGObject (python3-gi, python3-gobject-base or python-gobject). Run movinkpad-host --check")

    conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    name = conn.get_unique_name()[1:].replace(".", "_")
    dest, path, iface = "org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.ScreenCast"
    context = GLib.MainContext.default()

    def request(method, args_fn):
        """Call a portal method that answers through a Request object, wait for its Response signal."""
        token = "mh" + secrets.token_hex(6)
        rpath = "/org/freedesktop/portal/desktop/request/%s/%s" % (name, token)
        box = []
        subs = [conn.signal_subscribe(None, "org.freedesktop.portal.Request", "Response", rpath, None,
                                      Gio.DBusSignalFlags.NONE, lambda *a: box.append(a[5].unpack()))]
        try:
            handle = conn.call_sync(dest, path, iface, method, args_fn(token), GLib.VariantType("(o)"), 0, -1, None).unpack()[0]
            if handle != rpath:   # the portal may hand back another request path: listen there too
                subs.append(conn.signal_subscribe(None, "org.freedesktop.portal.Request", "Response", handle, None,
                                                  Gio.DBusSignalFlags.NONE, lambda *a: box.append(a[5].unpack())))
            deadline = time.monotonic() + timeout
            while not box:
                if time.monotonic() > deadline:
                    raise PortalError("timed out waiting for the screen share dialog")
                if not context.iteration(False):
                    time.sleep(0.02)
        finally:
            for sub in subs:
                conn.signal_unsubscribe(sub)
        code, results = box[0]
        if code != 0:
            raise PortalError("screen share was %s" % ("cancelled" if code == 1 else "refused"))
        return results

    v = GLib.Variant
    modes = conn.call_sync(dest, path, "org.freedesktop.DBus.Properties", "Get", v("(ss)", (iface, "AvailableCursorModes")),
                           GLib.VariantType("(v)"), 0, -1, None).unpack()[0]
    order = (2, 1, 4) if cursor == "embedded" else (1, 2, 4)   # preferred first; only what the portal advertises
    cursor_mode = next((m for m in order if modes & m), None)
    if cursor_mode is None:
        raise PortalError("the portal offers no cursor mode")
    created = request("CreateSession", lambda t: v("(a{sv})", ({"handle_token": v("s", t), "session_handle_token": v("s", "mh" + secrets.token_hex(6))},)))
    session = created["session_handle"]
    request("SelectSources", lambda t: v("(oa{sv})", (session, {"handle_token": v("s", t), "types": v("u", 1),
                                                               "multiple": v("b", False), "cursor_mode": v("u", cursor_mode)})))
    started = request("Start", lambda t: v("(osa{sv})", (session, "", {"handle_token": v("s", t)})))
    streams = started.get("streams") or []
    if not streams:
        raise PortalError("the portal returned no stream")
    node, props = streams[0]
    reply, fds = conn.call_with_unix_fd_list_sync(dest, path, iface, "OpenPipeWireRemote",
                                                  v("(oa{sv})", (session, {})), GLib.VariantType("(h)"), 0, -1, None, None)
    fd = fds.get(reply.unpack()[0])
    size = tuple(props["size"]) if "size" in props else None
    return ScreenCast(conn, session, fd, node, size)
