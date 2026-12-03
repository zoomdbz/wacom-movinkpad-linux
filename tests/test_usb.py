import unittest
from unittest import mock

from movinkpad_host import display, usb

DEVICES = "List of devices attached\nSERIAL1 device usb:1-9 product:x model:DTHA116 device:y transport_id:4\n\n"


class FindTransport(unittest.TestCase):
    def test_picks_the_tablet_by_model(self):
        other = "SERIAL2 device usb:1-3 model:Pixel_9 transport_id:7\n"
        wireless = "192.0.2.5:5555 device product:x model:DTHA116 device:y transport_id:9\n"   # same tablet over wireless adb
        self.assertEqual(usb.find_transport(DEVICES + other + wireless), ("4", "SERIAL1"))
        self.assertEqual(usb.find_transport(DEVICES + other), ("4", "SERIAL1"))

    def test_errors_say_what_to_do(self):
        cases = {"List of devices attached\n\n": "no MovinkPad",
                 "List of devices attached\nSERIAL1 unauthorized usb:1-9 transport_id:4\n": "allow USB debugging",
                 "List of devices attached\n192.0.2.5:5555 unauthorized transport_id:6\n": "no MovinkPad",   # wireless, not USB
                 "List of devices attached\nSERIAL1 no permissions (user in plugdev group) usb:1-9 transport_id:4\n": "udev rule",
                 DEVICES + DEVICES.splitlines()[1].replace(":4", ":5") + "\n": "more than one"}
        for listing, words in cases.items():
            with self.assertRaisesRegex(usb.UsbError, words):
                usb.find_transport(listing)


class Detect(unittest.TestCase):
    def test_restarts_adb_once_on_stale_no_access_then_uses_usb(self):
        stale = "List of devices attached\nSERIAL1 no permissions (user in plugdev group) usb:1-9 transport_id:4\n"
        calls = []

        def fake(*args):
            calls.append(args)
            return DEVICES if ("kill-server",) in calls else stale
        with mock.patch.object(usb, "_adb", fake), mock.patch.object(usb, "_tablet_node_open", lambda: True):
            self.assertTrue(usb.detect())
        self.assertEqual(calls.count(("kill-server",)), 1)

    def test_no_restart_when_the_tablet_itself_is_not_open_to_this_user(self):
        stale = "List of devices attached\nSERIAL7 no permissions (user in plugdev group) usb:1-3 transport_id:4\n"   # e.g. a phone
        calls = []

        def fake(*args):
            calls.append(args)
            return stale
        with mock.patch.object(usb, "_adb", fake), mock.patch.object(usb, "_tablet_node_open", lambda: False):
            self.assertFalse(usb.detect())
        self.assertNotIn(("kill-server",), calls)

    def test_no_tablet_or_no_adb_means_wifi_without_restarting_adb(self):
        for listing in ("List of devices attached\n\n", usb.UsbError("adb not found")):
            calls = []

            def fake(*args):
                calls.append(args)
                if isinstance(listing, Exception):
                    raise listing
                return listing
            with mock.patch.object(usb, "_adb", fake):
                self.assertFalse(usb.detect())
            self.assertNotIn(("kill-server",), calls)


class ForwardsCleanup(unittest.TestCase):
    def test_reuses_existing_and_removes_only_its_own(self):
        calls = []

        def fake(*args):
            calls.append(args)
            if args == ("devices", "-l"):
                return DEVICES
            if args == ("forward", "--list"):
                made = [a[-1] for a in calls if "--no-rebind" in a]
                rebound = "SERIAL9 tcp:54836 tcp:54836\n" if made == ["tcp:54112", "tcp:54836"] else ""   # another client took it over
                return "SERIAL1 tcp:50110 tcp:50110\n" + ("SERIAL1 tcp:54112 tcp:54112\n" + rebound if made else "")
            return ""
        with mock.patch.object(usb, "_adb", fake):
            f = usb.Forwards((50110, 54112, 54836))
            f.open()
            f.close()
        made = [a for a in calls if "--no-rebind" in a]
        removed = [a for a in calls if "--remove" in a]
        self.assertEqual([a[-1] for a in made], ["tcp:54112", "tcp:54836"])
        self.assertEqual([a[-1] for a in removed], ["tcp:54112"])   # 54836 now belongs to another client
        self.assertTrue(all(a[:2] == ("-t", "4") for a in made + removed))

    def test_failed_cleanup_is_reported_and_kept(self):
        def fake(*args):
            if args == ("devices", "-l"):
                return DEVICES
            if args == ("forward", "--list"):
                return "SERIAL1 tcp:54112 tcp:54112\n" if fake.opened else ""
            if "--remove" in args:
                raise usb.UsbError("adb forward --remove failed")
            fake.opened = True
            return ""
        fake.opened = False
        with mock.patch.object(usb, "_adb", fake):
            f = usb.Forwards((54112,))
            f.open()
            with self.assertRaisesRegex(usb.UsbError, "could not remove.*tcp:54112"):
                f.close()
            self.assertEqual(f._made, ["tcp:54112"])   # still owned, so a later close can retry

    def test_refused_forward_is_never_claimed(self):
        calls = []

        def fake(*args):
            calls.append(args)
            if args == ("devices", "-l"):
                return DEVICES
            if args == ("forward", "--list"):   # another client made the same forward after our first read
                return "" if len(calls) < 3 else "SERIAL1 tcp:54112 tcp:54112\n"
            if "--no-rebind" in args:
                raise usb.UsbError("adb forward failed (exit 1)")
            return ""
        with mock.patch.object(usb, "_adb", fake):
            f = usb.Forwards((54112,))
            with self.assertRaisesRegex(usb.UsbError, "could not forward port 54112"):
                f.open()
        self.assertEqual(f._made, [])
        self.assertFalse(any("--remove" in a for a in calls))

    def test_timed_out_forward_with_unreadable_list_is_not_claimed(self):
        state = {"lists": 0}
        calls = []

        def fake(*args):
            calls.append(args)
            if args == ("devices", "-l"):
                return DEVICES
            if args == ("forward", "--list"):
                state["lists"] += 1
                if state["lists"] == 2:
                    raise usb.UsbError("adb forward --list failed")
                return "" if state["lists"] == 1 else "SERIAL1 tcp:54112 tcp:54112\n"   # then a competing match
            if "--no-rebind" in args:
                raise usb.AdbTimeout("adb did not answer")
            return ""
        with mock.patch.object(usb, "_adb", fake):
            f = usb.Forwards((54112,))
            with self.assertRaisesRegex(usb.UsbError, "could not be checked"):
                f.open()
            f.close()
        self.assertEqual(f._made, [])
        self.assertFalse(any("--remove" in a for a in calls))

    def test_port_taken_by_another_forward_fails(self):
        def fake(*args):
            return {("devices", "-l"): DEVICES, ("forward", "--list"): listing}.get(args, "")
        for listing in ("SERIAL1 tcp:50110 tcp:9999\n", "SERIAL9 tcp:50110 tcp:50110\n"):   # other port, other device
            with mock.patch.object(usb, "_adb", fake), self.assertRaisesRegex(usb.UsbError, "already forwarded"):
                usb.Forwards((50110,)).open()


class ScreenToggle(unittest.TestCase):
    def test_a_screen_already_on_is_not_claimed(self):
        calls, changed = [], []

        def fake(*args):
            calls.append(args)
            return "\x1b[1mDP-4\x1b[0m (enabled)\n"
        with mock.patch.object(display, "_randr", fake):
            display.enable("DP-4", on_change=lambda: changed.append(1))
        self.assertEqual(changed, [])
        self.assertNotIn(("enable", "DP-4"), calls)


class ScreenState(unittest.TestCase):
    def test_reads_colored_cosmic_randr_list(self):
        listing = ("\x1b[1mHDMI-A-1\x1b[0m \x1b[1;32m(enabled)\x1b[0m\n  Position: 0,0\n"
                   "\x1b[1mHDMI-A-10\x1b[0m \x1b[1;31m(disabled)\x1b[0m\n\x1b[1mDP-4\x1b[0m (disabled)\n")
        self.assertTrue(display.state("HDMI-A-1", listing))
        self.assertFalse(display.state("HDMI-A-10", listing))
        self.assertFalse(display.state("DP-4", listing))
        self.assertIsNone(display.state("DP-1", listing))


if __name__ == "__main__":
    unittest.main()
