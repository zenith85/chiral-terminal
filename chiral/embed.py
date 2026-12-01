"""Other programs' windows inside a floating window (X11): the android screen (scrcpy) and gitk.

The program runs in the floating window's terminal (its "log" tab); its window is moved into the
floating window and kept at its size. Point at it to type into it; when the pointer leaves, the
keyboard comes back to Chiral. Closing the floating window stops the program.
"""
import os

from gi.repository import GLib, Gtk


def _family(root):
    """root and every process under it."""
    if not root:
        return set()
    kids = {}
    for d in os.listdir('/proc'):
        if d.isdigit():
            try:
                with open('/proc/%s/stat' % d) as f:
                    ppid = int(f.read().rsplit(')', 1)[1].split()[1])
                kids.setdefault(ppid, []).append(int(d))
            except (OSError, ValueError, IndexError):
                pass
    seen, todo = set(), [root]
    while todo:
        p = todo.pop()
        if p not in seen:
            seen.add(p)
            todo.extend(kids.get(p, []))
    return seen


class Embedded(Gtk.DrawingArea):
    """Holds another program's X window: finds it (by its title, or as a window of a program started in
    this floating window's terminal), moves it in, and keeps it the size of this area."""

    def __init__(self, sub, title=None, shape=False, what='the window'):
        super().__init__()
        self.sub, self.title, self.shape, self.what = sub, title, shape, what
        self.disp = None
        self.child = None
        self.app_pid = None
        self.set_can_focus(True)
        self.add_events(0x3000)     # ENTER_NOTIFY_MASK | LEAVE_NOTIFY_MASK
        self.connect('draw', self._draw)
        self.connect('realize', self._realized)
        self.connect('size-allocate', lambda *_: self._fit())
        self.connect('leave-notify-event', self._leave)
        self.connect('unrealize', lambda *_: self.stop())
        self._tries = 0
        self._watch = 0             # the check below, while the phone is in
        self._has_keys = False      # the phone has the keyboard (the pointer is on it)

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
        """Wait for the window (up to ~20 s), then take it in."""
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
                if self._matches(w):
                    self._take(w)
                    return False
        except Exception as e:  # noqa: BLE001 - no X11 (Wayland) or Xlib missing
            self.sub.win.toast('cannot embed %s here (%s); it stays in its own window' % (self.what, e))
            return False
        if self._tries > 80:
            self.sub.win.toast('%s did not open · see the log tab' % self.what)
            from . import imageview
            imageview.show_tab(self.sub, 'hex')
            return False
        return True

    def _pid(self, w):
        """The process that owns window w: _NET_WM_PID, or the X server's answer (Tk does not set it)."""
        from Xlib import X
        prop = w.get_full_property(self.disp.intern_atom('_NET_WM_PID'), X.AnyPropertyType)
        if prop:
            return prop.value[0]
        try:
            from Xlib.ext import res
            ids = self.disp.res_query_client_ids([{'client': w.id, 'mask': res.LocalClientPIDMask}]).ids
            return ids[0].value[0] if ids and ids[0].value else None
        except Exception:  # noqa: BLE001 - no X-Resource extension
            return None

    def _matches(self, w):
        if self.title is not None:
            return w.get_wm_name() == self.title
        return self._pid(w) in _family(self.sub.term.chiral_pid)

    def _take(self, w):
        """Ask the window manager to let go of the window (ICCCM withdraw), then move it in once it has."""
        from Xlib import X
        from Xlib.protocol import event
        self.app_pid = self._pid(w)
        if self.shape:
            g = w.get_geometry()                # scrcpy opens at the phone's shape: the floating window takes it
            self._shape_to(g.width, g.height)
        root = self.disp.screen().root
        w.unmap()
        root.send_event(event.UnmapNotify(window=w, event=root, from_configure=False),
                        event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        self.disp.sync()
        self._wait = 0
        GLib.timeout_add(40, self._when_free, w)

    def _when_free(self, w):
        """Moves the window in once the window manager has given it back to the desktop (it takes
        framed windows like gitk's out of their frame first); about 2 s at most."""
        if self.get_window() is None:
            return False
        self._wait += 1
        try:
            root = self.disp.screen().root
            free = w.query_tree().parent.id == root.id
            state = w.get_full_property(self.disp.intern_atom('WM_STATE'), self.disp.intern_atom('WM_STATE'))
            if state and state.value and state.value[0] != 0:
                free = False                     # still managed (normal or iconic)
            if not free and self._wait < 50:
                return True
            w.reparent(self.disp.create_resource_object('window', self.get_window().get_xid()), 0, 0)
            w.map()
            self.child = w
            self._fit()
            self.disp.sync()
        except Exception:  # noqa: BLE001 - the window went away
            return False
        GLib.timeout_add(400, self._fit)
        if not self._watch:
            self._watch = GLib.timeout_add(150, self._check)
        return False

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
        except Exception:  # noqa: BLE001 - the program is gone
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
            self._has_keys = True
        except Exception:  # noqa: BLE001
            self.child = None

    def _give_keys_back(self):
        """The keyboard returns to Chiral (its window), so Ctrl+Shift+W and typing work again."""
        if not self._has_keys or self.disp is None:
            return
        self._has_keys = False
        top = self.get_toplevel()
        gdk_win = top.get_window() if top is not None else None
        if gdk_win is None:
            return
        try:
            from Xlib import X
            self.disp.create_resource_object('window', gdk_win.get_xid()).set_input_focus(
                X.RevertToParent, X.CurrentTime)
            self.disp.sync()
        except Exception:  # noqa: BLE001
            pass

    def _check(self):
        """Every 150 ms while the phone is in: keys go back to Chiral once the pointer leaves the
        window; it is taken back in if the desktop pulled it out; the program ending shows its log."""
        if self.child is None or self.get_window() is None:
            self._watch = 0
            return False
        try:
            mine = self.get_window().get_xid()
            if self.child.query_tree().parent.id != mine:        # escaped to the desktop: back in
                w, self.child = self.child, None
                self._watch = 0
                self._take(w)
                return False
            if self._has_keys:
                p = self.child.query_pointer()
                g = self.child.get_geometry()
                if not (0 <= p.win_x < g.width and 0 <= p.win_y < g.height):
                    self._give_keys_back()
        except Exception:  # noqa: BLE001 - the window is gone: the program stopped
            self.child = None
            self._give_keys_back()
            self.sub.win.toast('%s stopped · the log tab says why · Ctrl+Shift+W closes it' % self.what)
            from . import imageview
            imageview.show_tab(self.sub, 'hex')
            self._watch = 0
            return False
        return True

    def _leave(self, _w, ev):
        if ev.detail.value_nick == 'inferior':           # the pointer went onto the embedded window
            self.focus_phone()
        return False

    def stop(self):
        """Give the window back to the desktop (so it is not destroyed under it) and stop its program."""
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = 0
        self._give_keys_back()
        child, self.child = self.child, None
        if child is not None and self.disp is not None:
            try:
                child.unmap()
                child.reparent(self.disp.screen().root, 0, 0)
                self.disp.sync()
            except Exception:  # noqa: BLE001
                pass
        if self.app_pid:
            try:
                os.kill(self.app_pid, 15)
            except OSError:
                pass
            self.app_pid = None
