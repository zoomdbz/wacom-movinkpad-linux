import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

from movinkpad_host import check


def os_release(text):
    f = tempfile.NamedTemporaryFile("w", delete=False)
    f.write(text)
    f.close()
    return f.name


class Family(unittest.TestCase):
    def test_reads_id_and_id_like(self):
        cases = {'ID=pop\nID_LIKE="ubuntu debian"\n': "debian", "ID=fedora\n": "fedora", 'ID="rocky"\nID_LIKE="rhel centos fedora"\n': "fedora",
                 "ID=endeavouros\nID_LIKE=arch\n": "arch", "ID=cachyos\nID_LIKE=arch\n": "arch", "ID=gentoo\n": None}
        for text, fam in cases.items():
            path = os_release(text)
            try:
                self.assertEqual(check.family(path), fam, text)
            finally:
                os.unlink(path)
        self.assertIsNone(check.family("/nonexistent/os-release"))


class InstallLines(unittest.TestCase):
    def test_one_command_for_a_known_family_all_three_otherwise(self):
        self.assertEqual(check.install_lines(["pipewire", "gobject"], "arch"), ["sudo pacman -S gst-plugin-pipewire python-gobject"])
        lines = check.install_lines(["x264"], None)
        self.assertEqual(lines[:3], ["debian: sudo apt install gstreamer1.0-plugins-ugly", "fedora: sudo dnf install gstreamer1-plugins-ugly",
                                     "arch: sudo pacman -S gst-plugins-ugly"])
        self.assertIn("RPM Fusion", lines[3])
        self.assertEqual(check.install_lines(["bad", "openh264"], "debian"), ["sudo apt install gstreamer1.0-plugins-bad"])   # one package, once
        self.assertEqual(check.install_lines([], "debian"), [])


class Run(unittest.TestCase):
    def test_a_missing_part_fails_and_names_its_packages(self):
        results = [("ok", "PyGObject", None), ("fail", "H.264 encoder: none works", ("x264", "openh264")),
                   ("fail", "/dev/uinput is not writable", None), ("note", "adb", "adb")]
        out = io.StringIO()
        with mock.patch.object(check, "checks", lambda: results), mock.patch.object(check, "family", lambda: "fedora"), \
                contextlib.redirect_stdout(out):
            code = check.run()
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("sudo dnf install gstreamer1-plugin-openh264 gstreamer1-plugins-ugly", text)
        self.assertIn("Optional", text)
        self.assertIn("sudo dnf install android-tools", text)

    def test_notes_alone_pass(self):
        with mock.patch.object(check, "checks", lambda: [("ok", "x", None), ("note", "adb", "adb")]), \
                mock.patch.object(check, "family", lambda: "debian"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check.run(), 0)


class X11Session(unittest.TestCase):
    def test_portal_parts_are_optional_on_x11(self):
        env = {"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "X-Cinnamon"}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.dict(sys.modules, {"gi": None}), \
                mock.patch.object(check.shutil, "which", lambda t: "/usr/bin/" + t), \
                mock.patch.object(check.video, "_element_exists", lambda e: e != "pipewiresrc"), \
                mock.patch.object(check.video, "find_encoder", lambda *a: "x264"), \
                mock.patch.object(check, "_portal_screencast", lambda: (False, "no portal")), \
                mock.patch.object(check, "_run", lambda a: "1.26.1"), \
                mock.patch.object(check.display, "pick", lambda: "X11"), \
                mock.patch.object(check.os.path, "exists", lambda p: True), mock.patch.object(check.os, "access", lambda p, m: True), \
                mock.patch.object(check, "family", lambda: "debian"), contextlib.redirect_stdout(out):
            code = check.run()
        text = out.getvalue()
        self.assertEqual(code, 0, text)
        self.assertNotIn("To install what is missing", text)
        self.assertIn("gstreamer1.0-pipewire", text.split("Optional")[1])
        self.assertIn("python3-gi", text.split("Optional")[1])


if __name__ == "__main__":
    unittest.main()
