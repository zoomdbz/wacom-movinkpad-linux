import json
import unittest
from unittest import mock

from movinkpad_host import display

# Listings in each tool's own format (cosmic-randr as seen on COSMIC; the others built from the tools' source code:
# libkscreen configserializer.cpp, wlr-randr main.c print_state_json; xrandr as printed on this machine)
COSMIC = ("\x1b[1mHDMI-A-1\x1b[0m \x1b[1;32m(enabled)\x1b[0m\n  Position: 0,0\n"
          "\x1b[1mHDMI-A-10\x1b[0m \x1b[1;31m(disabled)\x1b[0m\n\x1b[1mDP-4\x1b[0m (disabled)\n")
KSCREEN = json.dumps({"outputs": [{"id": 1, "name": "eDP-1", "enabled": True, "connected": True},
                                  {"id": 2, "name": "HDMI-A-1", "enabled": False, "connected": True},
                                  {"id": 3, "name": "DP-9", "connected": True}]})   # no Disable capability: no "enabled" key
WLR = json.dumps([{"name": "DP-1", "description": "x", "enabled": True}, {"name": "HEADLESS-1", "description": None, "enabled": False}])
XRANDR = ("Screen 0: minimum 16 x 16, current 9600 x 3600, maximum 32767 x 32767\n"
          "HDMI-A-4 connected 2880x1620+0+224 (normal left inverted right x axis y axis) 530mm x 300mm\n"
          "   2880x1620     59.96*+\n"
          "DP-2 connected primary 1920x1080+2880+0 (normal left inverted right x axis y axis) 600mm x 340mm\n"
          "DP-3 connected (normal left inverted right x axis y axis)\n"
          "VIRTUAL1 disconnected (normal left inverted right x axis y axis)\n")


class Parsers(unittest.TestCase):
    def test_each_tool_listing(self):
        self.assertEqual(display._cosmic(COSMIC), {"HDMI-A-1": True, "HDMI-A-10": False, "DP-4": False})
        self.assertEqual(display._kscreen(KSCREEN), {"eDP-1": True, "HDMI-A-1": False, "DP-9": None})
        self.assertEqual(display._wlr(WLR), {"DP-1": True, "HEADLESS-1": False})
        self.assertEqual(display._xrandr(XRANDR), {"HDMI-A-4": True, "DP-2": True, "DP-3": False, "VIRTUAL1": False})


class Pick(unittest.TestCase):
    def test_backend_from_the_session(self):
        have = lambda tool: "/usr/bin/" + tool
        cases = {("wayland", "COSMIC"): "COSMIC", ("wayland", "KDE"): "KDE", ("wayland", "sway"): "wlroots",
                 ("wayland", "Hyprland"): "wlroots", ("x11", "KDE"): "X11", ("x11", "XFCE"): "X11"}
        for (session, desktop), want in cases.items():
            self.assertEqual(display.pick({"XDG_SESSION_TYPE": session, "XDG_CURRENT_DESKTOP": desktop}, have), want)
        with self.assertRaisesRegex(display.DisplayError, "GNOME"):
            display.pick({"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, have)
        with self.assertRaisesRegex(display.DisplayError, "kscreen-doctor"):
            display.pick({"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"}, lambda tool: None)


class Toggle(unittest.TestCase):
    def run_with(self, backend, listings):
        calls = []

        def fake(b, args):
            calls.append(tuple(args))
            return listings[min(len([c for c in calls if c == tuple(display.BACKENDS[b][1])]) - 1, len(listings) - 1)] \
                if tuple(args) == tuple(display.BACKENDS[b][1]) else ""
        return calls, fake

    def test_turns_on_with_the_backend_command_and_waits(self):
        on = json.dumps({"outputs": [{"name": "HDMI-A-1", "enabled": True}]})
        calls, fake = self.run_with("KDE", [KSCREEN, on])
        changed = []
        with mock.patch.object(display, "_run", fake):
            display.enable("HDMI-A-1", on_change=lambda: changed.append(1), backend="KDE")
        self.assertIn(("output.HDMI-A-1.enable",), calls)
        self.assertEqual(changed, [1])

    def test_a_screen_already_on_is_not_claimed(self):
        calls, fake = self.run_with("wlroots", [WLR])
        changed = []
        with mock.patch.object(display, "_run", fake):
            display.enable("DP-1", on_change=lambda: changed.append(1), backend="wlroots")
        self.assertEqual(changed, [])
        self.assertNotIn(("--output", "DP-1", "--on"), calls)

    def test_unknown_or_unswitchable_screen_fails(self):
        for name in ("NOPE-1", "DP-9"):   # DP-9: KDE says it cannot be disabled, so it is not ours to switch
            calls, fake = self.run_with("KDE", [KSCREEN])
            with mock.patch.object(display, "_run", fake), self.assertRaisesRegex(display.DisplayError, "no screen named"):
                display.enable(name, backend="KDE")

    def test_disable_only_when_on(self):
        calls, fake = self.run_with("X11", [XRANDR])
        with mock.patch.object(display, "_run", fake):
            display.disable("DP-3", backend="X11")   # already off
            display.disable("DP-2", backend="X11")
        self.assertEqual([c for c in calls if "--off" in c], [("--output", "DP-2", "--off")])


class X11Area(unittest.TestCase):
    def test_primary_by_default_named_on_request(self):
        areas, primary = display._xrandr_areas(XRANDR)
        self.assertEqual(areas, {"HDMI-A-4": (0, 224, 2880, 1620), "DP-2": (2880, 0, 1920, 1080)})   # DP-3 is connected but off
        self.assertEqual(primary, "DP-2")
        with mock.patch.object(display, "_run", lambda b, a: XRANDR), mock.patch.object(display.shutil, "which", lambda t: "/usr/bin/" + t):
            self.assertEqual(display.x11_area(), (2880, 0, 1920, 1080))
            self.assertEqual(display.x11_area("HDMI-A-4"), (0, 224, 2880, 1620))
            with self.assertRaisesRegex(display.DisplayError, "no screen named DP-3"):
                display.x11_area("DP-3")


class DefaultSource(unittest.TestCase):
    def test_x11_session_sends_with_x11(self):
        from movinkpad_host.cli import default_source
        self.assertEqual(default_source({"XDG_SESSION_TYPE": "x11"}), "x11")
        self.assertEqual(default_source({"XDG_SESSION_TYPE": "wayland"}), "portal")
        self.assertEqual(default_source({}), "portal")


if __name__ == "__main__":
    unittest.main()
