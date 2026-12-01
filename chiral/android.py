"""Android screens: while a phone is connected over adb, the top bar shows an "adb scrcpy" chip.

A click opens the phone's screen in a floating window: scrcpy runs in the window's terminal (its "log"
tab) and its own window is moved inside Chiral (X11). Point at the screen to type into the phone; the
mouse drives it as on the phone. Closing the floating window stops scrcpy.
"""
import os
import shlex
import shutil
import subprocess
import threading
import time

from gi.repository import GLib

from . import embed

POLL_S = 3
_listeners = []
_devices = []           # [(serial, model)]
_polling = False


def adb_path():
    found = shutil.which('adb')
    if found:
        return found
    for root in (os.environ.get('ANDROID_HOME'), os.environ.get('ANDROID_SDK_ROOT'), '~/Android/Sdk'):
        if root:
            p = os.path.join(os.path.expanduser(root), 'platform-tools', 'adb')
            if os.access(p, os.X_OK):
                return p
    return None


def scrcpy_path():
    return shutil.which('scrcpy') or next((p for p in ('/usr/local/bin/scrcpy', '/snap/bin/scrcpy')
                                           if os.access(p, os.X_OK)), None)


def available():
    return bool(adb_path() and scrcpy_path())


def _list():
    try:
        out = subprocess.run([adb_path(), 'devices', '-l'], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == 'device':
            info = dict(p.split(':', 1) for p in parts[2:] if ':' in p)
            found.append((parts[0], info.get('model', parts[0]).replace('_', ' ')))
    return found


def _poll():
    global _devices
    while _listeners:
        now = _list()
        if now != _devices:
            _devices = now
            GLib.idle_add(_tell)
        time.sleep(POLL_S)


def _tell():
    for cb in list(_listeners):
        cb(_devices)
    return False


def watch(cb):
    """cb(devices) now and whenever phones come or go. One poller serves every window."""
    global _polling
    _listeners.append(cb)
    cb(_devices)
    if not _polling and available():
        _polling = True

        def run():
            global _polling
            try:
                _poll()
            finally:
                _polling = False
        threading.Thread(target=run, daemon=True).start()


def unwatch(cb):
    if cb in _listeners:
        _listeners.remove(cb)


def devices():
    return list(_devices)


def command(serial, title):
    """The shell line the floating window runs: scrcpy, and a note when it stops."""
    env = 'ADB=%s ' % shlex.quote(adb_path())
    line = '%s%s --serial %s --window-title %s --window-borderless --window-x 0 --window-y 0' % (
        env, shlex.quote(scrcpy_path()), shlex.quote(serial), shlex.quote(title))
    return ['bash', '-c', '%s; printf "\\nscrcpy stopped (exit %%s) · close this window with Ctrl+Shift+W\\n" $?; '
                          'exec sleep infinity' % line]


def ScreenView(sub, title):
    """The phone's screen: scrcpy's window, found by its title; the floating window takes the phone's shape."""
    return embed.Embedded(sub, title=title, shape=True, what='the phone screen')
