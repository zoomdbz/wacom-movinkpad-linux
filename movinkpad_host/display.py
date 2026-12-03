"""Turn a screen on for a session and off after it, with COSMIC's cosmic-randr (no root needed).

Meant for the tablet's own virtual screen, so it only shows in the display settings while
the tablet is in use.
"""

import re
import shutil
import subprocess
import time

TIMEOUT = 10
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class DisplayError(Exception):
    pass


def _randr(*args):
    tool = shutil.which("cosmic-randr")
    if not tool:
        raise DisplayError("cosmic-randr not found. --output works on COSMIC only.")
    try:
        r = subprocess.run([tool, *args], capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise DisplayError("cosmic-randr %s did not answer within %d s" % (args[0], TIMEOUT))
    if r.returncode != 0:
        raise DisplayError("cosmic-randr %s failed: %s" % (" ".join(args), r.stderr.strip()[:200]))
    return r.stdout


def state(name, listing):
    """True if `name` is enabled in a `cosmic-randr list` output, False if disabled, None if absent."""
    for line in ANSI.sub("", listing).splitlines():
        if line.split(" ", 1)[0] == name:
            return "(enabled)" in line
    return None


def enable(name, on_change=lambda: None, wait=TIMEOUT):
    """Turn `name` on if it is off. on_change runs just before the switch, so a caller can undo even a half-done enable."""
    now = state(name, _randr("list"))
    if now is None:
        raise DisplayError("there is no screen named %s. For the tablet screen, run apply.sh first (see the README)." % name)
    if now:
        return   # already on: not ours to turn off later
    on_change()
    _randr("enable", name)
    end = time.monotonic() + wait
    while not state(name, _randr("list")):   # the share dialog lists only enabled screens
        if time.monotonic() > end:
            raise DisplayError("%s did not turn on within %d s" % (name, wait))
        time.sleep(0.2)


def disable(name):
    if state(name, _randr("list")):
        _randr("disable", name)
