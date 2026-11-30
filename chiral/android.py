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

from gi.repository import GLib, Gtk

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


class ScreenView(Gtk.DrawingArea):
    """Holds scrcpy's window: finds it by its title, moves it in, keeps it the size of this area."""

    def __init__(self, sub, title):
        super().__init__()
        self.sub, self.title = sub, title
        self.disp = None
        self.child = None
        self.scrcpy_pid = None
        self.set_can_focus(True)
        self.add_events(0x3000)     # ENTER_NOTIFY_MASK | LEAVE_NOTIFY_MASK
        self.connect('draw', self._draw)
        self.connect('realize', self._realized)
        self.connect('size-allocate', lambda *_: self._fit())
        self.connect('leave-notify-event', self._leave)
        self.connect('unrealize', lambda *_: self.stop())
        self._tries = 0

    def _draw(self, _w, cr):
        cr.set_source_rgb(0, 0, 0)
        cr.paint()
        return True

    def _realized(self, *_):
        from .window import gi_x11
        gi_x11()
        self.get_window().ensure_native()
        GLib.timeout_add(250, self._find)

    def _find(self):
        """Wait for scrcpy's window (up to ~20 s), then take it in."""
        if self.get_window() is None:
            return False
        self._tries += 1
        try:
            from Xlib import X, display
            if self.disp is None:
                self.disp = display.Display()
            root = self.disp.screen().root
            clients = root.get_full_property(self.disp.intern_atom('_NET_CLIENT_LIST'), X.AnyPropertyType)
            for xid in (clients.value if clients else []):
                w = self.disp.create_resource_object('window', xid)
                if w.get_wm_name() == self.title:
                    self._take(w)
                    return False
        except Exception as e:  # noqa: BLE001 - no X11 (Wayland) or Xlib missing
            self.sub.win.toast('android screen: cannot embed scrcpy here (%s); it stays in its own window' % e)
            return False
        if self._tries > 80:
            self.sub.win.toast('scrcpy did not open a screen · see the log tab')
            from . import imageview
            imageview.show_tab(self.sub, 'hex')
            return False
        return True

    def _take(self, w):
        from Xlib import X
        pid = w.get_full_property(self.disp.intern_atom('_NET_WM_PID'), X.AnyPropertyType)
        self.scrcpy_pid = pid.value[0] if pid else None
        parent = self.disp.create_resource_object('window', self.get_window().get_xid())
        g = w.get_geometry()                    # scrcpy opens at the phone's shape: the floating window takes it
        self._shape_to(g.width, g.height)
        w.unmap()
        self.disp.sync()
        w.reparent(parent, 0, 0)
        w.map()
        self.child = w
        self._fit()
        self.disp.sync()
        GLib.timeout_add(400, self._fit)        # the window manager lets go a moment later

    def _shape_to(self, pw, ph):
        if pw <= 0 or ph <= 0:
            return
        sub = self.sub
        area_w, area_h = sub.win.workspace_size()
        extra_w = sub.w - self.get_allocated_width()          # borders around the screen
        extra_h = sub.h - self.get_allocated_height()          # title bar and borders
        h = min(int(area_h * 0.85), area_h - 40) - extra_h
        w = int(h * pw / ph)
        if w > area_w * 0.6:
            w = int(area_w * 0.6)
            h = int(w * ph / pw)
        sub.place(area_w - (w + extra_w) - 30, 20, w + extra_w, h + extra_h)

    def _fit(self):
        if self.child is None or self.disp is None:
            return False
        a = self.get_allocation()
        try:
            self.child.configure(x=0, y=0, width=max(1, a.width), height=max(1, a.height))
            self.disp.sync()
        except Exception:  # noqa: BLE001 - scrcpy is gone
            self.child = None
        return False

    def focus_phone(self):
        """Keys go to the phone while the pointer is on its screen."""
        if self.child is None:
            return
        try:
            from Xlib import X
            self.child.set_input_focus(X.RevertToParent, X.CurrentTime)
            self.disp.sync()
        except Exception:  # noqa: BLE001
            self.child = None

    def _leave(self, _w, ev):
        if ev.detail.value_nick == 'inferior':           # the pointer went onto the phone's screen
            self.focus_phone()
        return False

    def stop(self):
        """Give scrcpy's window back to the desktop (so it is not destroyed under it) and stop scrcpy."""
        child, self.child = self.child, None
        if child is not None and self.disp is not None:
            try:
                child.unmap()
                child.reparent(self.disp.screen().root, 0, 0)
                self.disp.sync()
            except Exception:  # noqa: BLE001
                pass
        if self.scrcpy_pid:
            try:
                os.kill(self.scrcpy_pid, 15)
            except OSError:
                pass
            self.scrcpy_pid = None
