"""The Chiral window: a plain terminal with hidden edges. Ctrl+H draws every key.

  Shift + arrows, the station:   ← / → new split on that side   ↑ command bar   ↓ window bar
  Alt+Shift + arrows, places:    ← file tree   → favorites and recent folders   (↑ ↓ free)
  AI agents: Shift+↑ → "AI agent" opens Claude in a floating window that watches your terminals
  The file tree (also by the left edge if tree.hover is on): moving through it shows a live
        preview window: folders as a shell there, binaries in hex, text read-only. Space keeps the preview
  Ctrl+Shift+T new sub-terminal · Ctrl+Shift+W close it · Ctrl+Shift+E Claude explains last failure
  Ctrl+Shift+C / V copy / paste · Ctrl + / - / 0 font of the focused terminal
  Ctrl + mouse wheel: zoom the terminal under the mouse · Ctrl+0 back to automatic size
  Ctrl+← / Ctrl+→ move focus: file tree, main terminal, sub-terminals 1..n, Claude (open ones only)

"smart" Shift+arrows: when a program such as nano is running in the focused terminal, Shift+arrows go
to that program; Ctrl+Shift+arrows always reach Chiral.
"""
import copy
import itertools
import os
import shlex
import subprocess
import sys
import time

from gi.repository import GLib, Gdk, Gio, Gtk, Vte

from . import config, crt, fonts, shell, strands, themes
from .bars import CommandBar, Toast, WindowBar
from .awareness import AwarenessBar
from .agents import AgentManager
from . import android, bible, embed, imageview, keysheet, mediaview, places, tabs
from .session import RemoteView, ShareServer
from .side import Column
from .strands import StrandField
from .subwin import SubWindow
from .tree import FileTree


def gi_x11():
    """Load GdkX11 so X11 windows get their workspace methods (not there on Wayland)."""
    import gi
    gi.require_version('GdkX11', '3.0')
    from gi.repository import GdkX11  # noqa: F401

# Shift + arrows: the terminal station. Alt+Shift + arrows: places (↑ and ↓ are still free)
EDGE_KEYS = {Gdk.KEY_Left: 'column-left', Gdk.KEY_Right: 'column', Gdk.KEY_Down: 'bar', Gdk.KEY_Up: 'cmd'}
PLACE_KEYS = {Gdk.KEY_Left: 'tree', Gdk.KEY_Right: 'places'}
MODS = Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK | Gdk.ModifierType.SUPER_MASK
SHIFT = Gdk.ModifierType.SHIFT_MASK
CTRL_SHIFT = Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK
CTRL = Gdk.ModifierType.CONTROL_MASK
ALT_SHIFT = Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.MOD1_MASK
CONTEXT_ENTRIES = 12
BG_FRAME_MS = 80            # strands background: ~12 frames a second
CRT_STRAND_EVERY = 3        # ... on CRT themes every 3rd: 4 frames a second (the tube picture is reused)
_seeds = itertools.count(7)
CONTEXT_LINES = 60


def _rgba(hex_color):
    c = Gdk.RGBA()
    c.parse(hex_color)
    return c


BORDER = 2   # px; dim when unfocused, accent color on the focused terminal


def framed(child):
    """Wrap a terminal in a border that lights up while it has focus."""
    frame = Gtk.EventBox()
    frame.get_style_context().add_class('chiral-frame')
    for side in ('start', 'end', 'top', 'bottom'):   # margins sit inside the frame, which paints them
        getattr(child, 'set_margin_' + side)(BORDER)
    frame.add(child)
    return frame


def set_lit(frame, on):
    ctx = frame.get_style_context()
    (ctx.add_class if on else ctx.remove_class)('focused')


def _unpack(result):
    """GDK getters return (found, value) or just value depending on the event: accept both."""
    if isinstance(result, tuple):
        return (bool(result[0]), result[1]) if len(result) == 2 else (bool(result[0]), result[1:])
    return True, result


class Dock(Gtk.EventBox):
    """Draws a column or the file tree in the floating layer, exactly where its placeholder sits in the
    layout. The placeholder keeps the space (the main terminal still squeezes); the dock can be raised
    above floating windows when it gets focus."""

    def __init__(self, child):
        super().__init__()
        self.set_visible_window(True)      # its own window: only windows can be restacked above others
        self.set_halign(Gtk.Align.START)
        self.set_valign(Gtk.Align.START)
        self.gw = self.gh = 1
        self.add(child)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_get_preferred_width(self):
        return self.gw, self.gw

    def do_get_preferred_height(self):
        return self.gh, self.gh

    def do_get_preferred_width_for_height(self, _h):
        return self.gw, self.gw

    def do_get_preferred_height_for_width(self, _w):
        return self.gh, self.gh

    def follow(self, slot, overlay):
        a = slot.get_allocation()
        pos = slot.translate_coordinates(overlay, 0, 0) if slot.get_mapped() else None
        if not pos or a.width < 2 or a.height < 2:
            if self.get_visible():
                self.hide()
            return
        x, y = int(pos[0]), int(pos[1])
        if (x, y, a.width, a.height) != (self.get_margin_start(), self.get_margin_top(), self.gw, self.gh):
            self.set_margin_start(max(0, x))
            self.set_margin_top(max(0, y))
            self.gw, self.gh = a.width, a.height
            self.queue_resize()
        if not self.get_visible():
            self.show()


def is_binary(path):
    try:
        with open(path, 'rb') as f:
            chunk = f.read(8192)
    except OSError:
        return False
    if b'\0' in chunk:
        return True
    try:
        chunk.decode('utf-8')
    except UnicodeDecodeError as e:
        return e.start < len(chunk) - 4      # a cut multi-byte char at the end is fine
    return False


OWN_KEYS = ('theme', 'accent', 'opacity')   # settings each window (and each tab) keeps for itself

# What one tab owns. The window works on the current tab's set through its own attributes
# (self.main_term, self.subs, self.cfg ...); switching tabs stores them in the old Tab and loads the new one.
TAB_ATTRS = ('cfg', 'theme', 'accent', 'cwd', 'subs', 'focused_sub', 'last_term', 'main_term', 'main_frame',
             'tiles', 'columns', 'active_tile', 'main_font_size', 'preview')


class Tab:
    """One instance inside the window: its terminals, splits, floating windows, folder and settings."""

    def __init__(self):
        self.name = ''
        self.dirty = True                 # its thumbnail needs drawing again


def scope_css(css, cls):
    """Limit every rule to widgets inside the window with style class `cls`."""
    out = []
    for rule in css.split('}'):
        if '{' not in rule:
            out.append(rule)
            continue
        selectors, body = rule.split('{', 1)
        scoped = []
        for sel in selectors.split(','):
            sel = sel.strip()
            scoped.append('.%s %s' % (cls, sel))
            if sel.startswith('.'):
                scoped.append('.%s%s' % (cls, sel))      # the window itself carries the class
        out.append(', '.join(scoped) + ' {' + body)
    return '}'.join(out)


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app, cwd, window_id=1):
        super().__init__(application=app, title='Chiral Terminal')
        self.window_id = window_id
        self.app = app
        self.cfg = copy.deepcopy(app.cfg)      # this window's own copy: its theme stays its own
        self.cwd = cwd
        self.theme, self.accent = themes.get(self.cfg)
        self.runtime = shell.Runtime(window_id)
        self.subs = []
        self.focused_sub = None
        self.last_term = None
        self.next_sid = 1
        self.hover_open = set()
        self.context = []
        self.set_default_size(1200, 760)
        self._main_fit_source = 0
        self.main_font_size = None
        self.active_tile = None
        self.preview = None
        self.settings_window = None
        self.last_saved_settings = None
        self._bg_t0 = time.monotonic()
        self._bg_frames = 0

        self.css = Gtk.CssProvider()
        self.css_class = 'chiral-w%d' % window_id    # the CSS below only styles this window
        self.get_style_context().add_class(self.css_class)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self.css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(outer)
        # the floating layer covers everything below the top bar: tree, main terminal and all columns,
        # so sub-terminals and AI agent windows float above all of them
        self.overlay = Gtk.Overlay()
        self.body = Gtk.Box()                        # the tab strip (a thumbnail per window) beside the overlay
        outer.pack_end(self.body, True, True, 0)
        self.body.pack_start(self.overlay, True, True, 0)
        root = Gtk.Box()
        self.overlay.add(root)
        self.tab_stack = Gtk.Stack()                 # one page per tab: its main terminal + columns
        root.pack_start(self.tab_stack, True, True, 0)
        self.tab = Tab()
        self.tabs = [self.tab]
        self._tab_close_asked = 0
        self._build_tab()

        # hidden edges
        self.tree = FileTree(self)
        self.tree_slot = Gtk.Box()                 # keeps the tree's space in the layout ...
        self.tree_slot.set_size_request(self.tree.panel_width(), -1)
        self.tree_dock = Dock(self.tree)           # ... the tree itself is drawn in the floating layer
        self.docks = [(self.tree_slot, self.tree_dock)]
        self._follow_source = 0
        self.bar = WindowBar(self)
        self.cmd = CommandBar(self)
        self.agents = AgentManager(self)
        self.share = ShareServer(self)            # N: share this window's terminals with your team
        self.aware = AwarenessBar(self)           # top bar: what is in the focused terminal's folder
        self.places = places.PlacesPanel(self)    # Alt+Shift+→: favorites and recent folders, on the right
        self.keysheet = keysheet.KeySheet(self)   # Ctrl+H: drawings of every key
        self.keysheet.set_no_show_all(True)
        self.tab_strip = tabs.TabStrip(self)
        self.tab_strip.set_no_show_all(True)       # apply_config shows it on the chosen side
        self.body.pack_start(self.tab_strip, False, False, 0)
        outer.pack_start(self.aware, False, False, 0)
        self.revealers = {
            'tree': self._revealer(self.tree_slot, Gtk.RevealerTransitionType.SLIDE_RIGHT, Gtk.Align.START, Gtk.Align.FILL),
            'bar': self._revealer(self.bar, Gtk.RevealerTransitionType.SLIDE_UP, Gtk.Align.FILL, Gtk.Align.END),
            'cmd': self._revealer(self.cmd, Gtk.RevealerTransitionType.SLIDE_DOWN, Gtk.Align.CENTER, Gtk.Align.START),
            'places': self._revealer(self.places, Gtk.RevealerTransitionType.SLIDE_LEFT, Gtk.Align.END, Gtk.Align.FILL),
        }
        self.left_zone = self._hot_zone(Gtk.Align.START, Gtk.Align.FILL, 3, -1, 'tree')
        self.bottom_zone = self._hot_zone(Gtk.Align.FILL, Gtk.Align.END, -1, 3, 'bar')
        self.toast_widget = Toast()
        self.top_layers = [self.left_zone, self.bottom_zone, self.revealers['bar'], self.revealers['places'],
                           self.revealers['cmd'], self.keysheet, self.toast_widget]
        self.overlay.add_overlay(self.tree_dock)
        for w in self.top_layers:
            self.overlay.add_overlay(w)
        self.tree_slot.connect('size-allocate', lambda *_: self._schedule_follow())
        self.overlay.connect('size-allocate', lambda *_: self._schedule_follow())
        # side panels take their own space: the main terminal squeezes instead of being covered
        root.pack_start(self.revealers['tree'], False, False, 0)
        root.reorder_child(self.revealers['tree'], 0)
        self.tree.connect('leave-notify-event', self._on_leave, 'tree')
        self.bar.connect('leave-notify-event', self._on_leave, 'bar')
        self.revealers['cmd'].connect('notify::child-revealed', self._restore_focus_if_hidden)

        self.connect('key-press-event', self._on_key)
        self.connect('set-focus', self._on_set_focus)
        self.connect('destroy', lambda *_: (self.share.stop(), self.runtime.cleanup()))

        self.apply_config()
        self.spawn(self.main_term, role='main', win=0, cwd=cwd)
        self.last_term = self.main_term
        self.main_term.grab_focus()               # a new window is ready to type in
        self.aware.follow(cwd)
        GLib.timeout_add(400, self._poll_events)
        GLib.timeout_add(BG_FRAME_MS, self._bg_tick)

        monitor_file = Gio.File.new_for_path(config.CONFIG_PATH)
        self.cfg_monitor = monitor_file.monitor_file(Gio.FileMonitorFlags.NONE, None)
        self.cfg_monitor.connect('changed', self._on_config_changed)

    # ---------- tabs: several instances in one window ----------
    def _build_tab(self):
        """The current tab's main terminal and its tiles page (columns join it later)."""
        tab = self.tab
        self.tiles = Gtk.Box(homogeneous=True)       # main terminal + columns, equal widths
        self.columns = []
        self.main_term = self.make_terminal()
        self.main_term.chiral_is_app = False
        self.main_term.connect('child-exited', lambda *_: self.close_tab(tab, ask=False))
        self.main_frame = framed(self.main_term)
        self.tiles.pack_start(self.main_frame, True, True, 0)
        self.main_frame.connect('size-allocate', lambda *_: self.tab is tab and self._schedule_main_fit())
        self.tiles.show_all()
        self.tab_stack.add(self.tiles)

    def _stash(self):
        for a in TAB_ATTRS:
            setattr(self.tab, a, getattr(self, a))

    def _load(self, tab):
        for a in TAB_ATTRS:
            setattr(self, a, getattr(tab, a))
        self.tab = tab

    def tab_value(self, tab, attr):
        """An attribute of any tab: the current one lives on the window itself."""
        return getattr(self if tab is self.tab else tab, attr)

    def _in_tab(self, tab, fn):
        """Run fn with tab's set loaded, without showing it."""
        if tab is self.tab:
            return fn()
        cur = self.tab
        self._stash()
        self._load(tab)
        try:
            return fn()
        finally:
            self._stash()
            self._load(cur)

    def _tab_of(self, test):
        return next((t for t in self.tabs if t is not self.tab and test(t)), None)

    def _leave_tab(self):
        self._stash()
        for s in self.subs:
            s.set_child_visible(False)

    def _enter_tab(self):
        self.tab_stack.set_visible_child(self.tiles)
        for s in self.subs:
            s.set_child_visible(True)
        self.apply_config()
        self._schedule_follow()             # the old tab's splits hide, this one's come back
        self._schedule_main_fit()
        self.aware.cwd = None               # show this tab's folder (and name it)
        self.aware.follow(self.cwd_of(self.last_term or self.main_term) or self.cwd)
        self._refresh_bar()
        self.update_title()
        self.tab.dirty = True
        self.tab_strip.area.queue_draw()

    def new_tab(self, cwd=None):
        """A new tab: a fresh instance in this window, with the saved settings, in cwd (or where you are)."""
        cwd = cwd or self.focused_folder() or os.path.expanduser('~')
        if not os.path.isdir(cwd):
            cwd = os.path.expanduser('~')
        self._leave_tab()
        tab = Tab()
        self.tabs.append(tab)
        self.tab = tab
        self.cfg = copy.deepcopy(self.app.cfg)
        self.theme, self.accent = themes.get(self.cfg)
        self.cwd = cwd
        self.subs, self.focused_sub, self.last_term, self.active_tile = [], None, None, None
        self.main_font_size, self.preview = None, None
        self._build_tab()
        self._enter_tab()
        self.spawn(self.main_term, role='main', win=0, cwd=cwd)
        self.last_term = self.main_term
        self.main_term.grab_focus()
        return tab

    def switch_tab(self, tab):
        if tab is self.tab or tab not in self.tabs:
            return
        self._leave_tab()
        self._load(tab)
        self._enter_tab()
        self._focus_back()

    def step_tab(self, step):
        if len(self.tabs) > 1:
            self.switch_tab(self.tabs[(self.tabs.index(self.tab) + step) % len(self.tabs)])

    def close_tab(self, tab, ask=True):
        """Close a tab and everything in it. The last tab closes the window."""
        if tab not in self.tabs or self.in_destruction():
            return
        if len(self.tabs) == 1:
            self.close()
            return
        if ask:
            busy = self._in_tab(tab, lambda: sorted({self._foreground_name(t) or 'a program'
                                                     for t in self.all_terminals() if self.term_busy(t)}))
            now = time.monotonic()
            if busy and now - self._tab_close_asked > 5:
                self._tab_close_asked = now
                self.toast('that tab runs %s · close it again within 5 s to go ahead' % ', '.join(busy[:3]))
                return
        was_current = tab is self.tab

        def empty():
            for s in list(self.subs):
                self.close_sub(s, refocus=False)
            for c in list(self.columns):
                self.close_column(c)
        self._in_tab(tab, empty)
        i = self.tabs.index(tab)
        self.tabs.remove(tab)
        tiles = self.tab_value(tab, 'tiles')
        if was_current:
            self._load(self.tabs[min(i, len(self.tabs) - 1)])
            self._enter_tab()
            self._focus_back()
        tiles.destroy()                     # its terminals go with it (their shells get a hangup)
        tabs.forget(tab)
        self.update_title()
        self.tab_strip.area.queue_draw()

    def set_tab_name(self, name):
        self.tab.name = name
        self.update_title()

    def update_title(self):
        """The window's name mixes every tab's project: "Chiral [api · web · notes]"."""
        names = []
        for t in self.tabs:
            if t.name and t.name not in names:
                names.append(t.name)
        self.set_title('Chiral [%s]' % ' · '.join(names) if names else 'Chiral Terminal')

    # ---------- building blocks ----------
    def _revealer(self, child, transition, halign, valign):
        r = Gtk.Revealer()
        r.set_transition_type(transition)
        r.set_halign(halign)
        r.set_valign(valign)
        r.add(child)
        return r

    def _hot_zone(self, halign, valign, w, h, panel):
        zone = Gtk.EventBox()
        zone.set_visible_window(False)
        zone.set_halign(halign)
        zone.set_valign(valign)
        zone.set_size_request(w, h)
        zone.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK)
        zone.connect('enter-notify-event', lambda *_: self._hover(panel))
        return zone

    def make_terminal(self):
        t = Vte.Terminal()
        t.set_scrollback_lines(10000)
        t.set_mouse_autohide(True)
        t.set_audible_bell(False)
        t.chiral_pid = None
        t.chiral_sub = None
        t.chiral_is_app = False
        t.chiral_keys_first = False    # True: Chiral's keys win even while a program runs (agents, previews)
        t.chiral_column = None
        t.chiral_font = None
        t.chiral_zoom = 0             # main / Claude: points added to the configured size
        t.chiral_scroll = 0.0
        t.chiral_tab = self.tab
        t.connect('contents-changed', lambda *_: setattr(t.chiral_tab, 'dirty', True))
        t.connect('scroll-event', self._on_scroll)
        t.chiral_field = StrandField(next(_seeds))
        t.set_clear_background(False)      # we paint the background (and the strands) ourselves
        t.chiral_crt = crt.Phosphor(t, self._crt_animates, lambda: self.cfg.get('crt_bend', crt.BEND),
                                    over=lambda cr, w, h: self._draw_strands(t, cr, w, h),
                                    look=lambda: self._gpu_look(t), use_gpu=lambda: bool(self.cfg.get('gpu', True)))
        t.connect('draw', self._draw_crt)  # first: the CRT theme shows the terminal through its phosphor
        for sig in ('button-press-event', 'button-release-event', 'motion-notify-event'):
            t.connect(sig, self._crt_pointer)  # ... and the mouse goes through its curved glass
        t.connect('draw', self._draw_background)
        self._style_terminal(t)
        return t

    def place_tab_strip(self):
        side = self.cfg.get('tab_panel', 'right')
        self.tab_strip.set_visible(side in ('left', 'right'))
        self.body.reorder_child(self.tab_strip, 0 if side == 'left' else 1)
        self.tab.dirty = True
        self.tab_strip.area.queue_draw()

    def _crt_on(self):
        return bool(getattr(self, 'theme', {}).get('crt'))

    def _crt_animates(self):
        return self._crt_on()               # the fading is the theme itself, so "animations: off" leaves it on

    def _draw_crt(self, t, cr):
        if not self._crt_on() or t.chiral_crt.inner:
            return False                    # the normal drawing (or the CRT's own offscreen pass)
        return t.chiral_crt.draw(cr)

    def _crt_pointer(self, t, ev):
        """With the curved CRT glass, a click lands on the letter you see there: move the event to the
        matching point of the flat picture before the terminal reads it."""
        k = t.chiral_crt.k
        if self._crt_on() and k:
            ev.x, ev.y = crt.bend_source(ev.x, ev.y, t.get_allocated_width(), t.get_allocated_height(), k)
        return False

    def _draw_background(self, t, cr):
        """Runs before the terminal draws its text: background colour, then the strands."""
        th = self.theme
        bg, fg = _rgba(th['bg']), _rgba(th['fg'])
        cr.set_source_rgb(bg.red, bg.green, bg.blue)
        cr.paint()
        if not self._crt_on():                       # CRT: the tube draws them on top of its picture
            self._draw_strands(t, cr, t.get_allocated_width(), t.get_allocated_height())
        return False

    def _gpu_look(self, t):
        """What the GPU's tube shader needs besides the picture: colours, and the strands with full sway."""
        th = self.theme
        fg, bg = _rgba(th['fg']), _rgba(th['bg'])
        now = time.monotonic() - self._bg_t0
        on = self.cfg.get('background', 'strands') == 'strands'
        return {'bg': (bg.red, bg.green, bg.blue), 'fg': (fg.red, fg.green, fg.blue), 't': now,
                'strength': self._strand_strength(), 'alpha': strands.ALPHA, 'knot_alpha': strands.KNOT_ALPHA,
                'strands': t.chiral_field.gpu_params(now) if on else []}

    def _draw_strands(self, t, cr, w, h):
        if self.cfg.get('background', 'strands') != 'strands':
            return
        fg = _rgba(self.theme['fg'])
        crt_on = self._crt_on()
        t.chiral_field.draw(cr, w, h, time.monotonic() - self._bg_t0, (fg.red, fg.green, fg.blue),
                            self._strand_strength() * (0.6 if crt_on else 1.0), simple=crt_on)

    def _strand_strength(self):
        try:
            return max(0.0, min(100.0, float(self.cfg.get('strands_strength', 50)))) / 20.0
        except (TypeError, ValueError):
            return 2.5

    def window_opacity(self):
        """This window's opacity in % (30 = see-through, 100 = solid)."""
        try:
            return int(max(30, min(100, float(self.cfg.get('opacity', 100)))))
        except (TypeError, ValueError):
            return 100

    def set_window_opacity(self, pct, save=True):
        """The top bar slider: only this window changes; new windows start from the last value."""
        self.cfg['opacity'] = int(pct)
        self.set_opacity(self.window_opacity() / 100.0)
        if save:
            try:
                config.set_top_level_raw('opacity', str(self.window_opacity()))
            except OSError as e:
                self.toast('could not save: %s' % e)

    @staticmethod
    def _count_entries(folder, limit=2000):
        """(folders, files) directly inside `folder`, hidden ones left out; stops counting at `limit`."""
        dirs = files = 0
        try:
            with os.scandir(folder) as it:
                for n, e in enumerate(it):
                    if n >= limit:
                        break
                    if e.name.startswith('.'):
                        continue
                    try:
                        if e.is_dir():
                            dirs += 1
                        else:
                            files += 1
                    except OSError:
                        files += 1
        except OSError:
            pass
        return dirs, files

    def _update_strand_counts(self):
        """Each terminal's strands mirror its folder: one per entry, thick for folders, thin for files."""
        now = time.monotonic() - self._bg_t0
        for t in self.all_terminals():
            if not t.get_mapped():
                continue
            folder = self.cwd_of(t)
            if folder == getattr(t, 'chiral_strand_folder', None) and now - getattr(t, 'chiral_strand_time', -99) < 8:
                continue
            t.chiral_strand_folder, t.chiral_strand_time = folder, now
            before = t.chiral_field.counts
            t.chiral_field.set_counts(*self._count_entries(folder), now)
            if t.chiral_field.counts != before:
                t.queue_draw()

    def _bg_tick(self):
        """Move the strands: redraw visible terminals. Slow when Chiral is not the active window."""
        self._bg_frames += 1
        if self._bg_frames % 25 == 1 and self.cfg.get('background', 'strands') == 'strands':
            self._update_strand_counts()             # about every 2 seconds
        if (self.cfg.get('background', 'strands') != 'strands'
                or self.cfg.get('animations', 'normal') == 'off'):
            return True
        crt_on = self._crt_on()
        on_gpu = crt_on and self.main_term.chiral_crt.on_gpu()
        if crt_on and not on_gpu:   # CRT on the CPU: a calm sway at 4 frames a second over the kept tube picture,
            if not self.is_active() or self._bg_frames % CRT_STRAND_EVERY:   # and only in the window in use
                return True
        elif not self.is_active() and self._bg_frames % 12:
            return True                              # about once a second in the background (GPU or no CRT)
        for t in self.all_terminals():
            if t.get_mapped():
                if crt_on:
                    t.chiral_crt.strands_only = True     # the text picture is reused, only the strands move
                t.queue_draw()
        return True

    def _style_terminal(self, t):
        th = self.theme
        t.set_colors(_rgba(th['fg']), _rgba(th['bg']), [_rgba(c) for c in th['palette']])
        t.set_color_cursor(_rgba(self.accent))
        t.set_color_cursor_foreground(_rgba(th['bg']))
        t.set_cell_height_scale(float(self.cfg['font'].get('line_height', 1.0)))
        if t.chiral_sub is None:
            f = self.cfg['font']
            t.set_font(fonts.desc(f.get('family', 'Monospace'), self._zoomed(f.get('size', 12), t)))
        t.queue_draw()                       # e.g. the CRT glass took a new curve

    def spawn(self, term, role, win, cwd, argv=None, done=None, extra_env=None, env=None):
        argv = argv or self.runtime.shell_argv()
        if env is None:                      # env given: used as is (the locked team shell)
            env = self.runtime.env(self.cfg, role, win) + ['%s=%s' % kv for kv in (extra_env or {}).items()]

        def spawned(t, pid, error, *_):
            if error:
                t.feed(('\r\nchiral: could not start %s: %s\r\n' % (argv[0], error.message)).encode())
                return
            t.chiral_pid = pid
            if done:
                done(pid)
        term.spawn_async(Vte.PtyFlags.DEFAULT, cwd if os.path.isdir(cwd or '') else os.path.expanduser('~'),
                         argv, env, GLib.SpawnFlags.SEARCH_PATH, None, None, -1, None, spawned, None)

    # ---------- settings ----------
    def apply_config(self):
        self.theme, self.accent = themes.get(self.cfg)
        self.set_opacity(self.window_opacity() / 100.0)
        if getattr(self, 'aware', None):
            self.aware.update_hidden()
            self.aware.update_opacity()
        if getattr(self, 'tab_strip', None):
            self.place_tab_strip()
        th, acc = self.theme, self.accent
        family = self.cfg['font'].get('family', 'Monospace')
        # base look for this window's ordinary widgets. GTK's light/dark switch is shared by every
        # window, so each window paints its own instead of flipping it
        css = '''
        .background, popover, popover.background, menu, .menu {{ background-color: {pane}; color: {fg}; }}
        popover, menu {{ border: 1px solid {line}; }}
        headerbar, .titlebar {{ background-image: none; background-color: {hdr}; color: {fg}; border-color: {line};
                 box-shadow: none; }}
        headerbar .title, headerbar .subtitle {{ color: {fg}; }}
        label {{ color: inherit; }}
        button {{ background-image: none; background-color: {hdr}; color: {fg}; border-color: {line};
                 box-shadow: none; text-shadow: none; -gtk-icon-shadow: none; }}
        button:hover {{ background-color: alpha({acc}, 0.25); }}
        button:checked, button:active {{ background-color: alpha({acc}, 0.45); }}
        button.flat, button.image-button.flat {{ background-color: transparent; }}
        entry, spinbutton, textview, textview text {{ background-image: none; background-color: {bg}; color: {fg};
                 border-color: {line}; box-shadow: none; caret-color: {acc}; }}
        entry selection, textview text selection, label selection {{ background-color: alpha({acc}, 0.45); }}
        list, row, stacksidebar, viewport, scrolledwindow {{ background-color: {pane}; color: {fg}; }}
        row:hover {{ background-color: alpha({acc}, 0.12); }}
        switch {{ background-image: none; background-color: {hdr}; border-color: {line}; color: {fg}; }}
        switch slider {{ background-image: none; background-color: {fg}; border-color: {line}; box-shadow: none; }}
        scale trough, progressbar trough {{ background-image: none; background-color: {hdr}; border-color: {line}; }}
        scale highlight, progressbar progress {{ background-image: none; background-color: {acc}; border-color: {acc}; }}
        scale slider {{ background-image: none; background-color: {fg}; border-color: {line}; }}
        scrollbar, scrollbar trough {{ background-color: transparent; border: none; }}
        scrollbar slider {{ background-color: {dim}; }}
        .dim-label {{ color: {dim}; opacity: 1; }}
        .chiral-panel {{ background-color: {pane}; color: {fg}; }}
        .chiral-places {{ border-left: 1px solid {line}; }}
        .chiral-fav {{ background-image: none; background-color: {hdr}; color: {acc}; border: 1px solid {line}; }}
        .chiral-panel treeview, .chiral-panel list, .chiral-panel row {{ background-color: {pane}; color: {fg}; font-family: "{family}"; }}
        .chiral-panel treeview:selected, .chiral-panel row:selected {{ background-color: {hdr}; color: {acc}; }}
        .chiral-panel label {{ font-family: "{family}"; }}
        .chiral-panel entry {{ background-color: {bg}; color: {fg}; font-family: "{family}"; border: 1px solid {acc};
                              border-radius: 0; box-shadow: none; padding: 5px 8px; caret-color: {acc}; }}
        .chiral-cmd {{ border: 1px solid {line}; border-top: none; }}
        separator {{ background-color: {line}; min-width: 1px; min-height: 1px; }}
        .chiral-sub, .chiral-frame {{ background-color: {dim}; }}
        .chiral-sub.focused, .chiral-frame.focused {{ background-color: {acc}; }}
        .chiral-sub {{ border-radius: 0; }}
        .chiral-sub.agent {{ border-radius: 9px; }}
        .chiral-title {{ background-color: {hdr}; color: {fg}; font-family: "{family}"; font-size: 9pt; }}
        .chiral-title label {{ padding-left: 6px; }}
        .chiral-sub.focused .chiral-title {{ background-color: {acc}; color: #0c0d0f; }}
        .chiral-title button {{ padding: 0 6px; min-height: 0; min-width: 0; border: none; background: none;
                               box-shadow: none; color: inherit; font-family: "{family}"; }}
        .chiral-meta {{ opacity: 0.75; }}
        .chiral-media {{ background-color: {bg}; color: {fg}; }}
        .chiral-media button {{ color: {fg}; }}
        .chiral-title button.chiral-tab {{ opacity: 0.55; }}
        .chiral-title button.chiral-tab.active {{ opacity: 1; font-weight: bold; }}
        .chiral-grip {{ background-image: linear-gradient(135deg, transparent 55%, {line} 55%); }}
        .chiral-sub.focused .chiral-grip {{ background-image: linear-gradient(135deg, transparent 55%, {acc} 55%); }}
        .chiral-bar button {{ padding: 1px 8px; min-height: 0; border: none; border-radius: 0; box-shadow: none;
                             background: {hdr}; color: {fg}; font-family: "{family}"; }}
        .chiral-bar button.focused {{ background: {acc}; color: #0c0d0f; }}
        .chiral-bar button.hidden-win {{ color: {dim}; }}
        .chiral-dim {{ color: {dim}; }}
        .chiral-card {{ padding: 6px; border-radius: 10px; }}
        .chiral-share {{ padding: 0 6px; border-radius: 4px; font-weight: bold; }}
        .chiral-share.on {{ background-color: {acc}; color: #101010; }}
        .chiral-sub.remote {{ background-color: {palette5}; }}
        .chiral-frame.team {{ background-color: {palette5}; }}
        .chiral-frame.team.focused {{ background-color: {acc}; }}
        .chiral-frame.buzz, .chiral-frame.focused.buzz, .chiral-frame.team.buzz, .chiral-frame.team.focused.buzz,
        .chiral-sub.buzz, .chiral-sub.focused.buzz, .chiral-sub.remote.buzz {{ background-color: {palette1}; }}
        .chiral-sub.remote.focused {{ background-color: {acc}; }}
        .chiral-settings stacksidebar row:selected {{ background-color: {acc}; color: #101010; }}
        .chiral-settings switch:checked {{ background-color: {acc}; border-color: {acc}; }}
        .chiral-card:hover {{ background-color: alpha({acc}, 0.12); }}
        .chiral-card.selected {{ background-color: alpha({acc}, 0.35); }}
        .chiral-aware {{ background-color: {pane}; color: {fg}; }}
        .chiral-aware label {{ font-family: "{family}"; font-size: 9pt; }}
        .chiral-aware-item {{ padding: 0 4px; min-height: 0; min-width: 0; border: none; box-shadow: none;
                             background: none; color: {fg}; }}
        .chiral-aware-item:hover {{ background: {hdr}; }}
        .chiral-aware-tag {{ color: {palette6}; }}
        .chiral-accent {{ color: {acc}; }}
        .chiral-toast {{ background-color: {hdr}; color: {fg}; border: 1px solid {line}; font-family: "{family}"; }}
        vte-terminal {{ padding: 2px 4px; }}
        '''.format(family=family, acc=acc, palette6=th['palette'][6], palette5=th['palette'][5],
                   palette1=th['palette'][1], **th)
        self.css.load_from_data(scope_css(css, self.css_class).encode())
        if hasattr(self, 'aware'):
            self.aware.set_visible(bool(self.cfg.get('awareness', True)))
        ms = themes.ANIMATION_MS.get(self.cfg.get('animations', 'normal'), 120)
        for r in self.revealers.values():
            r.set_transition_duration(ms)
        self.toast_widget.set_transition_duration(ms)
        for t in self.all_terminals():
            self._style_terminal(t)
        self.main_font_size = None
        for t in self.tile_terms():
            t.chiral_font = None
        self._schedule_main_fit()
        for s in self.subs:
            s.font_size = None
            s.schedule_fit()

    def _on_config_changed(self, _mon, _file, _other, event):
        if event != Gio.FileMonitorEvent.CHANGES_DONE_HINT:
            return
        try:
            with open(config.CONFIG_PATH) as f:
                if f.read() == self.last_saved_settings:
                    return                  # our own save from the settings window: already applied
        except OSError:
            pass
        cfg, errors = config.load()
        self.app.cfg = cfg                  # new windows start from the saved settings
        mine = copy.deepcopy(cfg)
        for key in OWN_KEYS:                # theme and accent belong to each window
            if key in self.cfg:
                mine[key] = self.cfg[key]
        if mine == self.cfg and not errors:
            return                          # another window changed only its own theme
        self.cfg = mine
        self.apply_config()
        self.toast('settings: ' + errors[0] if errors else 'settings applied')

    def set_setting(self, key, value):
        self.cfg[key] = value
        self.apply_config()
        try:
            config.set_top_level(key, value)
        except OSError as e:
            self.toast('could not save: %s' % e)

    def set_flag(self, key, value):
        self.cfg[key] = value
        self.apply_config()
        try:
            config.set_top_level_raw(key, 'true' if value else 'false')
        except OSError as e:
            self.toast('could not save: %s' % e)

    def open_settings(self, page=None):
        """The settings window (Shift+↑ → settings / appearance / font ...), optionally at one page."""
        from .settings_gui import SettingsWindow
        if self.settings_window is None:
            self.settings_window = SettingsWindow(self)
            self.settings_window.connect('destroy', lambda *_: setattr(self, 'settings_window', None))
        if page:
            self.settings_window.stack.set_visible_child_name(page)
        self.settings_window.present()

    def open_settings_file(self):
        config.load()                 # creates the file on first use
        self.open_file(config.CONFIG_PATH)

    # ---------- terminals & focus ----------
    def all_terminals(self):
        return [self.main_term] + [c.term for c in self.columns] + [s.term for s in self.subs]

    def tile_terms(self):
        return [self.main_term] + [c.term for c in self.columns]

    # ---------- main terminal font follows its width ----------
    def _schedule_main_fit(self):
        if self._main_fit_source:
            GLib.source_remove(self._main_fit_source)
        self._main_fit_source = GLib.timeout_add(60, self._fit_main)

    @staticmethod
    def _zoomed(size, term):
        return max(6, min(40, size + term.chiral_zoom))

    def zoom_terminal(self, t, step):
        """step +1 / -1 bigger / smaller, 0 back to automatic size."""
        if t.chiral_sub:
            t.chiral_sub.zoom(step)
            size, name = t.chiral_sub.font_size, 'window %d' % self.sub_number(t.chiral_sub)
        else:
            base = self.cfg['font'].get('size', 12)
            t.chiral_zoom = 0 if step == 0 else max(6 - base, min(40 - base, t.chiral_zoom + step))
            t.chiral_font = None
            self.main_font_size = None
            self._fit_main()
            size = t.chiral_font if t.chiral_column else self.main_font_size
            name = 'column %d' % t.chiral_column.number() if t.chiral_column else 'main terminal'
        self.toast_widget.show_text('%s: %spt%s' % (name, size, '' if step == 0 else ' · Ctrl+0 resets'), seconds=1.2)
        self._keep_panels_on_top()

    def _on_scroll(self, t, ev):
        _ok, state = _unpack(ev.get_state())
        if state & Gdk.ModifierType.SHIFT_MASK and not state & Gdk.ModifierType.CONTROL_MASK and t.chiral_sub:
            return self._resize_scroll(t.chiral_sub, ev)   # Shift + wheel: resize a floating window
        if not state & Gdk.ModifierType.CONTROL_MASK:
            return False                      # plain wheel: scrollback as usual
        has_dir, direction = _unpack(ev.get_scroll_direction())
        if has_dir and direction == Gdk.ScrollDirection.UP:
            self.zoom_terminal(t, 1)
        elif has_dir and direction == Gdk.ScrollDirection.DOWN:
            self.zoom_terminal(t, -1)
        else:
            deltas = ev.get_scroll_deltas()
            if not deltas[0]:
                return True
            dy = deltas[-1]
            t.chiral_scroll -= dy              # touchpads send many small steps: add them up
            while abs(t.chiral_scroll) >= 1:
                step = 1 if t.chiral_scroll > 0 else -1
                t.chiral_scroll -= step
                self.zoom_terminal(t, step)
        return True

    def _resize_scroll(self, sub, ev):
        has_dir, direction = _unpack(ev.get_scroll_direction())
        if has_dir and direction in (Gdk.ScrollDirection.UP, Gdk.ScrollDirection.DOWN):
            steps = [1 if direction == Gdk.ScrollDirection.UP else -1]
        else:
            deltas = ev.get_scroll_deltas()
            if not deltas[0]:
                return True
            sub.chiral_resize_acc = getattr(sub, 'chiral_resize_acc', 0.0) - deltas[-1]
            steps = []
            while abs(sub.chiral_resize_acc) >= 1:
                step = 1 if sub.chiral_resize_acc > 0 else -1
                sub.chiral_resize_acc -= step
                steps.append(step)
        for step in steps:
            factor = 1.08 if step > 0 else 1 / 1.08
            w, h = sub.w * factor, sub.h * factor
            cx, cy = sub.x + sub.w / 2, sub.y + sub.h / 2          # grow / shrink around the centre
            sub.prev_geom = None
            sub.place(cx - w / 2, cy - h / 2, w, h)
        if steps:
            self.toast_widget.show_text('window %d: %d×%d' % (self.sub_number(sub), sub.w, sub.h), seconds=0.8)
            self._keep_panels_on_top()
        return True

    def _fit_main(self):
        """Full width: the configured size. Squeezed by the side panels: a smaller font that keeps
        about the same number of columns, never below auto_min."""
        self._main_fit_source = 0
        if self.columns:
            self._fit_tiles()
            return False
        f = self.cfg['font']
        base = self._zoomed(f.get('size', 12), self.main_term)
        size = base
        if f.get('main_auto', True):
            full_w = self.get_child().get_allocated_width() - 2 * BORDER
            now_w = self.main_term.get_allocated_width()
            if now_w < full_w - 8:
                family = f.get('family', 'Monospace')
                cols = int(full_w / fonts.char_width(self.main_term, family, base))
                size = fonts.fit(self.main_term, now_w, dict(f, auto_columns=cols, auto_max=base,
                                                             auto_min=min(f.get('auto_min', 7), base)))
        if size != self.main_font_size:
            self.main_font_size = size
            self.main_term.set_font(fonts.desc(f.get('family', 'Monospace'), size))
        return False

    def _fit_tiles(self):
        """Main terminal and columns: the focused one at its normal size, the others smaller."""
        f = self.cfg['font']
        family = f.get('family', 'Monospace')
        drop = int(f.get('unfocused_drop', 3))
        low = int(f.get('auto_min', 7))
        active = self.active_tile if self.active_tile in self.tile_terms() else self.main_term
        for t in self.tile_terms():
            base = self._zoomed(f.get('size', 12), t)
            size = base if t is active else max(min(low, base), base - drop)
            if size != t.chiral_font:
                t.chiral_font = size
                t.set_font(fonts.desc(family, size))
            if t is self.main_term:
                self.main_font_size = size

    # ---------- terminal splits (Shift+→ adds one, Shift+← closes the last) ----------
    def add_column(self, folder=None, team=False, side='right'):
        """A new split at the outer edge of its side. self.columns stays in screen order, left to right."""
        col = Column(self, self.next_sid, folder or self.focused_folder(), team=team)
        col.side = 'left' if side == 'left' else 'right'
        self.next_sid += 1
        col.slot = Gtk.Box()                       # its share of the width ...
        col.dock = Dock(col.frame)                 # ... drawn in the floating layer, so it can come forward
        self.tiles.pack_start(col.slot, True, True, 0)
        if col.side == 'left':
            self.columns.insert(0, col)
            self.tiles.reorder_child(col.slot, 0)
        else:
            self.columns.append(col)
        self.overlay.add_overlay(col.dock)
        self.docks.append((col.slot, col.dock))
        col.slot.connect('size-allocate', lambda *_: self._schedule_follow())
        col.slot.show()
        col.dock.show_all()
        self.raise_layer(col.dock)
        col.start()
        self.main_term.chiral_font = None
        col.term.grab_focus()
        self._schedule_main_fit()
        self.aware.update_right()
        return col

    def close_outer_split(self):
        """Shift+←: close the last split, the one furthest out. With no splits it does nothing; a split
        running a program stays open (Ctrl+Shift+W still closes it)."""
        if not self.columns:
            return
        col = self.columns[-1]
        if self.term_busy(col.term):
            name = self._foreground_name(col.term) or 'a program'
            self.toast('that split is running %s · finish it, or close it with Ctrl+Shift+W' % name)
            return
        self.close_column(col)

    def remove_column(self):
        """Close the focused split, or the rightmost one when focus is elsewhere."""
        term = self.get_focus()
        col = getattr(term, 'chiral_column', None) if isinstance(term, Vte.Terminal) else None
        if col is None and self.columns:
            col = self.columns[-1]
        if col is None:
            self.toast('no split to close · Shift+→ adds one')
            return
        self.close_column(col)

    def close_column(self, col):
        if col not in self.columns:
            other = self._tab_of(lambda t: col in t.columns)
            if other:
                self._in_tab(other, lambda: self.close_column(col))
            return
        i = self.columns.index(col)
        had_focus = col.term.has_focus()
        self.columns.remove(col)
        self.docks = [d for d in self.docks if d[1] is not col.dock]
        self.tiles.remove(col.slot)
        self.overlay.remove(col.dock)
        col.slot.destroy()
        col.dock.destroy()
        if self.active_tile is col.term:
            self.active_tile = None
        if had_focus or self.last_term is col.term:
            (self.columns[i - 1].term if i > 0 else self.main_term).grab_focus()
        self.main_term.chiral_font = None
        self._schedule_main_fit()
        self.aware.update_right()

    def workspace_size(self):
        a = self.overlay.get_allocation()
        return max(a.width, 400), max(a.height, 300)

    def focused_terminal(self):
        f = self.get_focus()
        return f if isinstance(f, Vte.Terminal) else None

    def _on_set_focus(self, _win, widget):
        if widget is None:
            return
        set_lit(self.main_frame, widget is self.main_term)
        for c in self.columns:
            set_lit(c.frame, widget is c.term)
            if widget is c.term:
                self.raise_layer(c.dock)            # a focused column comes forward
        if widget is self.tree.view:
            self.raise_layer(self.tree_dock)
        if isinstance(widget, Vte.Terminal):
            if widget.chiral_sub is None or widget.chiral_sub is not self.preview:
                self.last_term = widget             # a preview is a quick look, not a place to return to
            if widget in self.tile_terms() and widget is not self.active_tile:
                self.active_tile = widget           # the focused column gets the bigger font
                if self.columns:
                    self._fit_tiles()
            self._mark_focused(widget.chiral_sub)
            if widget.chiral_sub:
                self.agents.touch(widget.chiral_sub)
            self.aware.follow(self.cwd_of(widget))
        elif getattr(widget, 'chiral_sub', None) is not None:
            self._mark_focused(widget.chiral_sub)     # the picture in an image window
        else:
            self._mark_focused(None)        # file tree or command bar: no terminal border is lit
        self._see_through(isinstance(widget, Vte.Terminal) and widget.chiral_sub is None)

    def _see_through(self, on):
        """Typing in the main terminal (or a column): the floating windows fade so you see the text under them."""
        pct = max(10, min(100, int(self.cfg.get('see_through', 30)))) if on else 100
        for s in self.subs:
            s.fade_to(pct / 100.0)

    def _mark_focused(self, sub):
        self.focused_sub = sub
        for s in self.subs:
            s.set_focused(s is sub)

    def _restore_focus_if_hidden(self, rev, _pspec):
        if not rev.get_child_revealed() and not rev.get_reveal_child():
            self._focus_back()

    def _focus_back(self):
        t = self.last_term if self.last_term in self.all_terminals() else self.main_term
        if t.chiral_sub and not t.chiral_sub.get_visible():
            t = self.main_term
        t.grab_focus()

    def _schedule_follow(self):
        if not self._follow_source:
            self._follow_source = GLib.idle_add(self._follow_docks)

    def _follow_docks(self):
        self._follow_source = 0
        for slot, dock in self.docks:
            dock.follow(slot, self.overlay)
        return False

    def raise_layer(self, widget):
        """Bring a column, the tree or a floating window in front of the others (the main terminal stays behind)."""
        self.overlay.reorder_overlay(widget, -1)
        self._keep_panels_on_top()

    def raise_tree(self):
        """Alt+Shift+←: the tree and its previews in front of everything, AI agents included."""
        self.raise_layer(self.tree_dock)
        for s in self.subs:
            if hasattr(s, 'preview_path'):
                self.overlay.reorder_overlay(s, -1)
        self._keep_panels_on_top()

    def _keep_panels_on_top(self):
        for w in self.top_layers:
            self.overlay.reorder_overlay(w, -1)

    def term_busy(self, t):
        """True when a program (not the shell prompt) owns the terminal: nano, vim, ..."""
        if t.chiral_is_app:
            return True
        pty = t.get_pty()
        if not pty or not t.chiral_pid:
            return False
        try:
            return os.tcgetpgrp(pty.get_fd()) != t.chiral_pid
        except OSError:
            return False

    # ---------- keys ----------
    def _on_key(self, _w, ev):
        mods = ev.state & MODS
        key = ev.keyval
        focus = self.get_focus()
        term = focus if isinstance(focus, Vte.Terminal) else None

        if self.keysheet_open():                     # Ctrl+H sheet: Esc or Ctrl+H closes, other keys wait
            if key == Gdk.KEY_Escape or (mods == CTRL and key in (Gdk.KEY_h, Gdk.KEY_H)):
                self.toggle_keysheet(False)
            return True
        if mods == CTRL and key in (Gdk.KEY_h, Gdk.KEY_H):
            self.toggle_keysheet(True)
            return True

        # inside the tree's preview window: Esc goes back to the tree
        in_sub = term.chiral_sub if term is not None else getattr(focus, 'chiral_sub', None)
        if in_sub is not None and in_sub is self.preview:
            if key == Gdk.KEY_Escape and mods == 0:
                if self.panel_open('tree'):
                    self.tree.view.grab_focus()
                else:
                    self.close_preview()
                    self._focus_back()
                return True

        if key in EDGE_KEYS and mods in (SHIFT, CTRL_SHIFT):
            if mods == SHIFT:
                if isinstance(focus, Gtk.Entry) and key in (Gdk.KEY_Left, Gdk.KEY_Right):
                    return False                      # text selection in the command bar
                if (term and self.cfg['keys'].get('shift_arrows', 'smart') == 'smart'
                        and not term.chiral_keys_first and self.term_busy(term)):
                    return False                      # nano & co. keep Shift+arrows
            if EDGE_KEYS[key] == 'column':
                self.add_column()                 # Shift+→ adds a split on the right ...
            elif EDGE_KEYS[key] == 'column-left':
                self.close_outer_split()          # ... and Shift+← closes the outermost one (none: nothing)
            else:
                self.toggle_panel(EDGE_KEYS[key])
            return True

        if key in PLACE_KEYS and mods == ALT_SHIFT:  # Alt+Shift+←: folder tree, Alt+Shift+→: places
            self.toggle_panel(PLACE_KEYS[key])
            return True

        if mods == CTRL and key in (Gdk.KEY_Page_Up, Gdk.KEY_Page_Down):
            self.step_tab(-1 if key == Gdk.KEY_Page_Up else 1)
            return True

        if mods == CTRL_SHIFT:
            name = Gdk.keyval_name(Gdk.keyval_to_lower(key))
            if name == 't':
                self.new_shell()
                return True
            if name == 'w' and self.focused_sub and (term is self.focused_sub.term
                                                      or focus is self.focused_sub.focus_widget()):
                self.close_sub(self.focused_sub)
                return True
            if name == 'w' and term is not None and term.chiral_column:
                self.close_column(term.chiral_column)
                return True
            if name == 'e':
                self.explain_last()
                return True
            if name == 'c' and term:
                term.copy_clipboard_format(Vte.Format.TEXT)
                return True
            if name == 'v' and term:
                term.paste_clipboard()
                return True
            if name == 'b' and term is not None and term.chiral_sub and getattr(term.chiral_sub, 'remote', None):
                term.chiral_sub.remote.buzz()        # ring the person whose terminal this is
                return True

        owner = term.chiral_sub if term is not None else getattr(focus, 'chiral_sub', None)
        if mods == CTRL and key in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab) and owner is not None and owner.tabs is not None:
            imageview.toggle_tab(owner)              # image <-> hex
            return True

        if mods == CTRL and key in (Gdk.KEY_Left, Gdk.KEY_Right):
            mode = self.cfg['keys'].get('ctrl_arrows', 'smart')
            in_tree = self.tree.view.has_focus()
            if mode != 'off' and not isinstance(focus, Gtk.Entry) and (term or in_tree):
                if not (mode == 'smart' and term and not term.chiral_keys_first and self.term_busy(term)):
                    self.cycle_focus(1 if key == Gdk.KEY_Right else -1)
                    return True

        if mods == CTRL and term and key in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_minus, Gdk.KEY_0):
            self.zoom_terminal(term, {Gdk.KEY_plus: 1, Gdk.KEY_equal: 1, Gdk.KEY_minus: -1, Gdk.KEY_0: 0}[key])
            return True

        if (key == Gdk.KEY_Escape and mods == 0 and not isinstance(focus, Gtk.Entry)
                and (self.panel_open('tree') or self.panel_open('bar') or self.panel_open('places'))):
            for name in ('tree', 'bar', 'places'):
                self.hide_panel(name)
            return True

        # window-bar letters (1-9 t h s) only when the bar was opened with Shift+↓, and only once:
        # a bar that appeared because the mouse touched the bottom edge never takes your typing
        if self.panel_open('bar') and 'bar' not in self.hover_open and mods == 0:
            if Gdk.KEY_1 <= key <= Gdk.KEY_9:
                n = key - Gdk.KEY_1
                if n < len(self.subs):
                    self.show_sub(self.subs[n])
                self.hide_panel('bar')
                return True
            if key in (Gdk.KEY_t, Gdk.KEY_h, Gdk.KEY_s):
                {Gdk.KEY_t: self.tile, Gdk.KEY_h: self.hide_all, Gdk.KEY_s: self.show_all_subs}[key]()
                self.hide_panel('bar')
                return True
            if Gdk.keyval_to_unicode(key) or key in (Gdk.KEY_Return, Gdk.KEY_BackSpace, Gdk.KEY_Tab):
                self.hide_panel('bar')                   # anything else: close the bar and type as usual
        return False

    # ---------- panels ----------
    def panel_open(self, name):
        return self.revealers[name].get_reveal_child()

    def toggle_panel(self, name):
        if self.panel_open(name):
            self.hide_panel(name)
        else:
            self.show_panel(name)

    def show_panel(self, name, by_hover=False):
        if name == 'tree':
            self.tree.reveal(self.focused_folder())   # where you are right now, selected
        elif name == 'bar':
            self.bar.rebuild()
        elif name == 'places':
            self.places.rebuild(self.focused_folder())
        if by_hover:
            self.hover_open.add(name)
        else:
            self.hover_open.discard(name)
        self.revealers[name].set_reveal_child(True)
        self._keep_panels_on_top()
        if name == 'tree':
            self.raise_tree()
        if by_hover:
            return
        if name == 'tree':
            self.tree.focus()
        elif name == 'cmd':
            self.cmd.open()
        elif name == 'places':
            self.places.focus()


    def hide_panel(self, name):
        if not self.panel_open(name):
            return
        self.hover_open.discard(name)
        if name == 'tree':                         # the tree lives in its dock, not in the revealer
            had_focus = self.tree.view.has_focus() or self.tree.rename_entry.has_focus()
        else:
            had_focus = self.revealers[name].get_focus_child() is not None
        self.revealers[name].set_reveal_child(False)
        if name == 'tree':
            in_preview = self.preview is not None and self.preview.term.has_focus()
            self.close_preview()           # a preview you did not keep goes away with the tree
            if in_preview:
                self._focus_back()
        if had_focus or name == 'cmd':
            self._focus_back()

    def _hover(self, name):
        if name == 'tree' and not self.cfg['tree'].get('hover', False):
            return False
        if not self.panel_open(name):
            self.show_panel(name, by_hover=True)
        return False

    def _on_leave(self, _w, ev, name):
        if ev.detail == Gdk.NotifyType.INFERIOR or name not in self.hover_open:
            return False
        self.hide_panel(name)
        return False

    # ---------- sub-terminals ----------
    def sub_number(self, sub):
        return self.subs.index(sub) + 1 if sub in self.subs else len(self.subs) + 1

    def new_sub(self, title, argv=None, cwd=None, app_mode=False, on_exit=None, agent=False, extra_env=None,
                focus=True, geom=None, remote=False, image=None, media=None):
        sub = SubWindow(self, self.next_sid, title, app_mode)
        sub.agent = agent
        if agent:
            sub.get_style_context().add_class('agent')
            sub.set_border(3)               # thick enough that the square content fits inside the rounded corners
            sub.set_rounded(9)
            self._accept_drops(sub)
        sub.term.chiral_keys_first = agent  # Chiral's keys still work inside an agent
        self.next_sid += 1
        self.subs.append(sub)
        sub.on_exit = on_exit
        area_w, area_h = self.workspace_size()
        n = len([s for s in self.subs if s is not sub and s.get_visible()])
        w, h = int(area_w * 0.55), int(area_h * 0.5)
        sub.place(*(geom or (60 + (n % 6) * 36, 36 + (n % 6) * 30, w, h)))
        sub.term.connect('child-exited', lambda _t, status: self.close_sub(sub, status))
        self.overlay.add_overlay(sub)
        self._keep_panels_on_top()
        sub.show_all()
        sub.update_title()
        sub.cwd = cwd or self.cwd
        sub.remote = None
        if remote:                          # a teammate's terminal: nothing runs here
            sub.get_style_context().add_class('remote')
        else:
            self.spawn(sub.term, role='agent' if agent else 'sub', win=sub.sid, cwd=sub.cwd, argv=argv, extra_env=extra_env)
        if image:
            imageview.add_image_tab(sub, image)       # tabs: image (the picture) and hex
        if media:
            path, autoplay = media                    # tabs: video (a player) and hex
            imageview.add_tabs(sub, mediaview.media_kind(path) or 'video', mediaview.MediaView(self, path, autoplay=autoplay))
        if focus:
            self.focus_sub(sub)
        else:                               # e.g. the tree's preview: on top, but focus stays where it is
            self.overlay.reorder_overlay(sub, -1)
            self._keep_panels_on_top()
        self._refresh_bar()
        return sub

    def open_android(self, serial=None):
        """The phone's screen (scrcpy) in a floating window; its terminal is the log tab."""
        found = android.devices()
        if not android.available():
            self.toast('android screen needs adb and scrcpy installed')
            return None
        if not found:
            self.toast('no android device on adb · plug it in and allow USB debugging')
            return None
        serial, model = next(((s, m) for s, m in found if s == serial), found[0])
        title = 'chiral-scrcpy-%d-%d' % (os.getpid(), self.next_sid)
        area_w, area_h = self.workspace_size()
        h = int(area_h * 0.85)
        sub = self.new_sub('android · %s' % model, argv=android.command(serial, title), focus=False,
                           geom=(area_w - int(h * 0.5) - 40, 20, int(h * 0.5), h))
        sub.android_serial = serial
        sub.meta.hide()                         # the terminal's size is no use here; the title gets the room
        sub.meta.set_no_show_all(True)
        imageview.add_tabs(sub, 'screen', android.ScreenView(sub, title), second='log')
        self.focus_sub(sub)
        return sub

    def new_shell(self, cwd=None):
        sub = self.new_sub('bash', cwd=cwd)
        sub.restore_as = 'shell'            # `restart chiral` brings it back
        return sub

    # ---------- restart chiral (new code, same windows) ----------
    def _foreground_name(self, t):
        try:
            with open('/proc/%d/comm' % os.tcgetpgrp(t.get_pty().get_fd())) as f:
                return f.read().strip()
        except (OSError, AttributeError):
            return t.chiral_sub.title if t.chiral_sub else 'a program'

    def busy_programs(self):
        """Programs that a restart would close (nano, vim, a build ...). Agents come back, so they don't count."""
        return [self._foreground_name(t) for t in self.all_terminals()
                if not (t.chiral_sub is not None and t.chiral_sub.agent) and self.term_busy(t)]

    def _restart_folder(self, t):
        """The folder to reopen a terminal in: where its front program is (a nested bash that did `cd`,
        a build ...), otherwise where its shell is."""
        try:
            front = os.readlink('/proc/%d/cwd' % os.tcgetpgrp(t.get_pty().get_fd()))
            if os.path.isdir(front):
                return front
        except (OSError, AttributeError):
            pass
        return self.cwd_of(t)

    def restart_state(self):
        """What `restart chiral` needs to bring this window back: the window, then every tab."""
        cur = self.tab
        self._stash()
        states = []
        for t in self.tabs:
            self._load(t)
            states.append(self._tab_state())
        self._load(cur)
        st = dict(states[0])                   # the first tab at the top level, as before tabs
        st.update({'pos': list(self.get_position()), 'size': list(self.get_size()),
                   'maximized': self.is_maximized(), 'desktop': self._desktop(),
                   'tabs': states, 'active': self.tabs.index(cur)})
        return st

    def _tab_state(self):
        """The current tab: its folder, own settings, splits and floating windows."""
        subs = []
        for s in self.subs:
            kind = getattr(s, 'agent_kind', None) if s.agent else getattr(s, 'restore_as', None)
            if kind and not s.remote:
                subs.append({'kind': kind, 'cwd': self._restart_folder(s.term), 'geom': [s.x, s.y, s.w, s.h],
                             'visible': s.get_visible(), 'bible': getattr(s, 'bible', False)})
        return {
            'cwd': self._restart_folder(self.main_term),
            'own': {k: self.cfg[k] for k in OWN_KEYS if k in self.cfg},
            'columns': [{'folder': c.folder if c.team else self._restart_folder(c.term), 'team': c.team,
                         'side': getattr(c, 'side', 'right')}
                        for c in self.columns],
            'subs': subs,
        }

    def _desktop(self):
        """The workspace this window is on (X11), so a restart puts it back there."""
        try:
            gi_x11()
            return self.get_window().get_desktop()
        except (AttributeError, TypeError, ValueError, ImportError):
            return None

    def _to_desktop(self, n):
        def move():
            try:
                gi_x11()
                self.get_window().move_to_desktop(n)
            except (AttributeError, TypeError, ValueError, ImportError):
                pass
            return False
        GLib.timeout_add(150, move)          # once the window is mapped

    def restore_state(self, st):
        own = st.get('own') or {}
        if own:
            self.cfg.update(own)
            self.apply_config()
        if st.get('size'):
            self.resize(*st['size'])
        if st.get('pos'):
            self.move(*st['pos'])
        if st.get('maximized'):
            self.maximize()
        if st.get('desktop') is not None:
            self._to_desktop(st['desktop'])

        def fill():                         # once the window has its size, so windows land where they were
            for i, ts in enumerate(st.get('tabs') or [st]):
                if i:
                    self.new_tab(ts.get('cwd'))
                    if ts.get('own'):
                        self.cfg.update(ts['own'])
                        self.apply_config()
                fill_tab(ts)
            tabs_now = self.tabs
            active = st.get('active', 0)
            if isinstance(active, int) and 0 <= active < len(tabs_now):
                self.switch_tab(tabs_now[active])
            self._focus_back()
            return False

        def fill_tab(st):
            lefts = [c for c in st.get('columns', []) if c.get('side') == 'left']
            for c in reversed(lefts):               # each left split goes to the outer edge
                self.add_column(c.get('folder'), team=c.get('team', False), side='left')
            for c in st.get('columns', []):
                if c.get('side') != 'left':
                    self.add_column(c.get('folder'), team=c.get('team', False))
            resumed = set()
            for s in st.get('subs', []):
                if s['kind'] == 'shell':
                    sub = self.new_shell(cwd=s.get('cwd'))
                else:
                    sub = self.agents.spawn(s.get('cwd'), s['kind'], resume=s.get('cwd') not in resumed,
                                            faith=s.get('bible', False))
                    resumed.add(s.get('cwd'))
                if s.get('geom'):
                    sub.place(*s['geom'])
                if not s.get('visible', True):
                    self.hide_sub(sub)
        GLib.timeout_add(300, fill)

    def _accept_drops(self, sub):
        """Folders and files dropped on an agent window (from Nautilus, the desktop or Chiral's tree) are
        typed into its prompt as paths, so you can tell the agent what to do with them."""
        sub.term.drag_dest_set(Gtk.DestDefaults.ALL,
                               [Gtk.TargetEntry.new('text/uri-list', 0, 0),
                                Gtk.TargetEntry.new('text/plain;charset=utf-8', 0, 1),
                                Gtk.TargetEntry.new('text/plain', 0, 1)],
                               Gdk.DragAction.COPY | Gdk.DragAction.LINK)
        sub.term.connect('drag-data-received', self._on_agent_drop, sub)

    def _on_agent_drop(self, term, _ctx, _x, _y, data, _info, _time, sub):
        uris = data.get_uris() or [u for u in (data.get_text() or '').splitlines() if u.strip()]
        paths = []
        for uri in uris:
            uri = uri.strip()
            if uri.startswith('file://'):
                try:
                    uri = GLib.filename_from_uri(uri)[0]
                except GLib.Error:
                    continue
            if uri.startswith('/'):
                paths.append(uri)
        if not paths:
            return
        text = ' '.join(shlex.quote(p) for p in paths) + ' '   # no Enter: you type what you want done
        try:
            term.feed_child(text.encode())
        except TypeError:
            term.feed_child_binary(text.encode())
        self.focus_sub(sub)

    def focus_sub(self, sub, grab=True):
        if sub not in self.subs:
            other = self._tab_of(lambda t: sub in t.subs)
            if other is None:
                return
            self.switch_tab(other)              # an agent chip or the window bar: go to its tab
        self.overlay.reorder_overlay(sub, -1)
        self._keep_panels_on_top()
        self._mark_focused(sub)
        target = sub.focus_widget()
        if grab and not target.has_focus():
            target.grab_focus()

    def show_sub(self, sub):
        sub.show()
        self.focus_sub(sub)
        self.hide_panel('bar')

    def hide_sub(self, sub):
        sub.hide()
        if self.focused_sub is sub:
            self._mark_focused(None)
            self.main_term.grab_focus()
        self._refresh_bar()

    def close_sub(self, sub, status=0, refocus=True):
        if sub not in self.subs:
            other = self._tab_of(lambda t: sub in t.subs)
            if other:
                self._in_tab(other, lambda: self.close_sub(sub, status, refocus=False))
            return
        self.subs.remove(sub)
        self.agents.forget(sub)
        if getattr(sub, 'remote', None):
            sub.remote.close()
        if sub.on_exit:
            cb, sub.on_exit = sub.on_exit, None
            cb(status)
        self.overlay.remove(sub)
        sub.destroy()
        for s in self.subs:
            s.update_title()
        if sub is self.preview:
            self.preview = None
        if hasattr(getattr(sub, 'tab_view', None), 'stop'):
            sub.tab_view.stop()                      # a video: stop it and free the decoder
        if refocus and (self.focused_sub is sub or self.focused_sub is None):
            self._mark_focused(None)
            visible = [s for s in self.subs if s.get_visible()]
            (visible[-1].term if visible else self.main_term).grab_focus()
        self._refresh_bar()

    # ---------- the tree moves the main terminal ----------
    def at_empty_prompt(self, t):
        """True when the shell is waiting at its prompt with nothing typed yet."""
        if self.term_busy(t):
            return False
        try:
            col, row = t.get_cursor_position()
            line = t.get_text_range(row, 0, row, max(0, col - 1), None, None)[0] or ''
        except (TypeError, GLib.Error):
            return False
        line = line.rstrip('\n').rstrip()
        return bool(line) and line[-1] in '$#>%'

    def keysheet_open(self):
        return self.keysheet.get_visible()

    def toggle_keysheet(self, on):
        if on:
            for name in ('tree', 'bar', 'places', 'cmd'):
                self.hide_panel(name)
            self.keysheet.show()
            self._keep_panels_on_top()
            self.keysheet.grab_focus()
        else:
            self.keysheet.hide()
            self._focus_back()

    def go_to_place(self, folder):
        """Places panel: the terminal you were in goes to `folder`; if a program runs there, a new split opens."""
        self.hide_panel('places')
        if not os.path.isdir(folder):
            self.toast('folder is gone: %s' % folder)
            return
        t = self.last_term if self.last_term in self.all_terminals() else self.main_term
        if self.at_empty_prompt(t):
            t.feed_child((' cd -- %s\r' % shlex.quote(folder)).encode())   # leading space: not in history
            t.grab_focus()
        else:
            self.add_column(folder)
            self.toast('a program is running there: opened a new split in %s' % os.path.basename(folder))

    def cd_main(self, folder):
        """The tree landed on a folder: the main terminal goes there (only at an empty prompt)."""
        t = self.main_term
        if not os.path.isdir(folder) or self.live_cwd(t) == os.path.realpath(folder):
            return False
        if not self.at_empty_prompt(t):
            return False
        # leading space: kept out of history (ignorespace)
        t.feed_child((' cd -- %s\r' % shlex.quote(folder)).encode())
        return True

    # ---------- the tree's live preview ----------
    def show_preview(self, path, is_dir):
        """One floating window that follows the tree selection: folder → a shell there (listing it),
        binary → hex viewer, text → read-only view. Focus stays in the tree."""
        old = self.preview if self.preview in self.subs else None
        if old:
            geom = (old.x, old.y, old.w, old.h)          # keep where the user put it
        else:
            aw, ah = self.workspace_size()
            x, y, w, h = min(320, aw // 3), 28, int(aw * 0.5), int(ah * 0.62)
            taken = {(o.x, o.y) for o in self.subs if getattr(o, 'locked', False)}
            while (x, y) in taken and x + w < aw - 40:     # don't cover a locked window: step aside
                x, y = x + 44, y + 36
            geom = (x, y, w, h)
        name = os.path.basename(path.rstrip('/')) or path
        folder = path if is_dir else os.path.dirname(path)
        env = None
        image = media = None
        if is_dir:
            argv, env = None, {'CHIRAL_STARTUP': 'ls -la --color=auto'}
        elif os.path.isfile(path) and mediaview.media_kind(path) and mediaview.available():
            argv, media = [sys.executable, '-m', 'chiral.hexview', path], (path, False)   # paused, silent
        elif os.path.isfile(path) and imageview.is_image(path):
            argv, image = [sys.executable, '-m', 'chiral.hexview', path], path
        elif is_binary(path):
            argv = [sys.executable, '-m', 'chiral.hexview', path]
        else:
            argv = ['less', '-R', '-M', path]
        sub = self.new_sub('preview · %s%s · esc: back' % (name, '/' if is_dir else ''), argv=argv, cwd=folder,
                           app_mode=not is_dir, extra_env=env, focus=False, geom=geom, image=image, media=media)
        sub.term.chiral_keys_first = True    # a quick look: Shift/Ctrl+arrows always reach Chiral
        sub.preview_path = path
        self._add_lock(sub)
        self.preview = sub
        if old:
            self.close_sub(old, refocus=False)

    def close_preview(self):
        if self.preview in self.subs:
            self.close_sub(self.preview, refocus=False)
        self.preview = None

    # the lock on a preview: open = follows the tree selection, closed = stays on its file
    def _add_lock(self, sub):
        btn = Gtk.Button()
        btn.set_relief(Gtk.ReliefStyle.NONE)
        btn.set_can_focus(False)
        btn.set_image(Gtk.Image())
        btn.connect('clicked', lambda *_: self.toggle_lock(sub))
        sub.lock_btn = btn
        sub.locked = False
        sub.add_title_widget(btn)
        self._show_lock(sub)

    def _show_lock(self, sub):
        btn = getattr(sub, 'lock_btn', None)
        if btn is None:
            return
        btn.get_image().set_from_icon_name('changes-prevent-symbolic' if sub.locked else 'changes-allow-symbolic',
                                           Gtk.IconSize.MENU)
        btn.set_tooltip_text('locked: stays on this file · click to follow the tree again' if sub.locked else
                             'following the tree · click (or Space in the tree) to lock it on this file')

    def toggle_lock(self, sub):
        if getattr(sub, 'locked', False):
            self.unlock_preview(sub)
        elif sub is self.preview:
            self.keep_preview()

    def keep_preview(self):
        """Lock the preview on its file: browsing the tree opens a new preview, this one stays."""
        sub = self.preview
        if sub not in self.subs:
            self.toast('no preview to lock')
            return
        self.preview = None
        sub.locked = True
        sub.term.chiral_keys_first = False   # a normal window now: programs keep their keys again
        sub.title = sub.title.replace('preview · ', '', 1).replace(' · esc: back', '')
        sub.update_title()
        self._show_lock(sub)
        self.toast('locked: ' + sub.title)

    def unlock_preview(self, sub):
        """Unlock: this window follows the tree selection again (the other follower closes)."""
        if sub not in self.subs:
            return
        if self.preview in self.subs and self.preview is not sub:
            self.close_sub(self.preview, refocus=False)
        sub.locked = False
        self.preview = sub
        sub.term.chiral_keys_first = True
        if not sub.title.startswith('preview · '):
            sub.title = 'preview · %s · esc: back' % sub.title
        sub.update_title()
        self._show_lock(sub)
        self.toast('following the tree again')

    # ---------- team sessions ----------
    def toggle_share(self):
        if self.share.on:
            self.share.stop()
            self.toast('sharing off')
            self.aware.update_share()
            return
        from .session import parse_peers
        from . import sandbox
        scfg = self.cfg.get('sharing', {})
        if not parse_peers(scfg.get('peers', [])):
            self.toast('add people in Settings → Team first')
            self.open_settings('team')
            return
        if scfg.get('mode', 'folder') == 'folder':
            folder = self.focused_folder()
            home = os.path.expanduser('~')
            if not sandbox.available():
                self.toast('bubblewrap (bwrap) is missing: sudo apt install bubblewrap')
                return
            if os.path.realpath(folder) in ('/', os.path.realpath(home)):
                if not self._ask('Share your whole %s?' % ('computer' if folder == '/' else 'home folder'),
                                 'Team members would see <b>everything</b> in <tt>%s</tt>. Usually you '
                                 '<tt>cd</tt> into a project folder first, e.g. <tt>~/work</tt>.'
                                 % GLib.markup_escape_text(folder), ok='Share it anyway'):
                    return
            team = self.share.team_column()
            if team is None or os.path.realpath(team.folder) != os.path.realpath(folder):
                if team is not None:
                    self.close_column(team)
                self.add_column(folder=folder, team=True)
            if self.share.start():
                self.toast('sharing %s · your team gets a locked terminal there, nothing outside it'
                           % folder.replace(home, '~', 1))
        elif self.share.start():
            self.toast('sharing your own terminals (full access)')
        self.aware.update_share()

    def buzzed(self, name):
        """A teammate rang us: shake, flash the borders, bell, a note, and a notification if we are not in front."""
        self.toast('%s is buzzing you' % name)
        try:
            self.get_display().beep()
        except Exception:
            pass
        if not self.is_active():
            self.set_urgency_hint(True)
            GLib.timeout_add(4000, lambda: (self.set_urgency_hint(False), False)[1])
            try:
                note = Gio.Notification.new('Chiral Terminal')
                note.set_body('%s is buzzing you' % name)
                self.app.send_notification('buzz', note)
            except Exception:
                pass
        self.shake()

    def shake(self):
        if getattr(self, '_shaking', False):
            return
        self._shaking = True
        gdk_win = self.get_window()
        state = gdk_win.get_state() if gdk_win else 0
        can_move = not (self.is_maximized() or state & Gdk.WindowState.FULLSCREEN)
        x0, y0 = self.get_position()
        offsets = [10, -10, 8, -8, 6, -6, 4, -4, 2, -2, 0]
        frames = [self.main_frame] + [c.frame for c in self.columns] + list(self.subs)

        def step(i=[0]):
            n = i[0]
            i[0] += 1
            done = n >= len(offsets)
            for f in frames:
                ctx = f.get_style_context()
                (ctx.add_class if (not done and n % 2 == 0) else ctx.remove_class)('buzz')
            if can_move:
                self.move(x0 + (0 if done else offsets[n]), y0)
            if done:
                self._shaking = False
                return False
            return True
        GLib.timeout_add(35, step)

    def open_remote(self, peer_name, ip, port, term_id, title):
        aw, ah = self.workspace_size()
        view = RemoteView(self, peer_name, ip, port, term_id, title)
        view.sub.place(int(aw * 0.1), 30, int(aw * 0.8), int(ah * 0.8))

    def _refresh_bar(self):
        self.aware.update_right()
        if self.panel_open('bar'):
            self.bar.rebuild()

    def tile(self):
        subs = self.subs
        if not subs:
            return
        area_w, area_h = self.workspace_size()
        cols = 1
        while cols * cols < len(subs):
            cols += 1
        rows = (len(subs) + cols - 1) // cols
        cw, ch = area_w // cols, area_h // rows
        for i, s in enumerate(subs):
            s.show()
            s.prev_geom = None
            s.place((i % cols) * cw, (i // cols) * ch, cw, ch)
        self._refresh_bar()

    def hide_all(self):
        for s in self.subs:
            s.hide()
        self._mark_focused(None)
        self.main_term.grab_focus()
        self._refresh_bar()

    def show_all_subs(self):
        for s in self.subs:
            s.show()
        if self.subs:
            self.focus_sub(self.subs[-1])
        self._refresh_bar()

    # ---------- opening things ----------
    def editor_argv(self):
        editor = self.cfg.get('editor') or os.environ.get('CHIRAL_REAL_EDITOR') or ''
        if not editor:
            env_editor = os.environ.get('EDITOR', '')
            editor = env_editor if env_editor and 'chiral-edit' not in env_editor else 'nano'
        return shlex.split(editor)

    def open_file(self, path, hex_view=None):
        path = os.path.abspath(path)
        if os.path.isdir(path):
            self.new_shell(cwd=path)
            return
        name = os.path.basename(path)
        if not hex_view and os.path.isfile(path) and mediaview.media_kind(path) and mediaview.available():
            self.new_sub('%s %s' % (mediaview.media_kind(path), name), argv=[sys.executable, '-m', 'chiral.hexview', path],
                         cwd=os.path.dirname(path), app_mode=True, media=(path, True))
            return
        if not hex_view and os.path.isfile(path) and imageview.is_image(path):
            self.new_sub('image ' + name, argv=[sys.executable, '-m', 'chiral.hexview', path],
                         cwd=os.path.dirname(path), app_mode=True, image=path)
            return
        if hex_view or (hex_view is None and os.path.exists(path) and is_binary(path)):
            self.new_sub('hex ' + name, argv=[sys.executable, '-m', 'chiral.hexview', path],
                         cwd=os.path.dirname(path), app_mode=True)
        else:
            argv = self.editor_argv() + [path]
            self.new_sub('%s %s' % (os.path.basename(argv[0]), name), argv=argv,
                         cwd=os.path.dirname(path), app_mode=True)

    def run_float(self, command, cwd=None):
        script = command + '\n__s=$?; printf "\\n\\033[2m[exit %s - Enter closes]\\033[0m" $__s; read _'
        self.new_sub(command[:50], argv=['/bin/bash', '-c', script], cwd=cwd, app_mode=True)

    def popout(self, argv, cwd, on_exit=None):
        title = ' '.join(os.path.basename(a) if i == 0 or '/' in a else a for i, a in enumerate(argv))[:60]
        if os.path.basename(argv[0]) in self.cfg.get('embed', []):
            return self.open_embedded(title, argv, cwd, on_exit)
        self.new_sub(title, argv=argv, cwd=cwd, app_mode=True, on_exit=on_exit)

    def open_embedded(self, title, argv, cwd, on_exit=None):
        """A window program (gitk) inside a floating window; its terminal output is the log tab.
        When the program quits, the floating window closes."""
        area_w, area_h = self.workspace_size()
        w, h = int(area_w * 0.7), int(area_h * 0.75)
        sub = self.new_sub(title, argv=['/bin/bash', '-c', 'exec "$@"', title] + list(argv), cwd=cwd,
                           on_exit=on_exit, focus=False, geom=((area_w - w) // 2, (area_h - h) // 4, w, h))
        sub.meta.hide()
        sub.meta.set_no_show_all(True)
        imageview.add_tabs(sub, 'window', embed.Embedded(sub, what=os.path.basename(argv[0])), second='log')
        self.focus_sub(sub)
        return sub

    def nautilus(self, path):
        path = os.path.abspath(path)
        uri = Gio.File.new_for_path(path).get_uri()
        method = 'ShowFolders' if os.path.isdir(path) else 'ShowItems'
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            bus.call_sync('org.freedesktop.FileManager1', '/org/freedesktop/FileManager1',
                          'org.freedesktop.FileManager1', method, GLib.Variant('(ass)', ([uri], '')),
                          None, Gio.DBusCallFlags.NONE, 3000, None)
        except GLib.Error:
            try:
                subprocess.Popen(['nautilus', '--select' if method == 'ShowItems' else '--new-window', path])
            except OSError as e:
                self.toast('could not open Nautilus: %s' % e)
                return
        self.toast('opened in Nautilus: ' + os.path.basename(path))

    # ---------- AI agents ----------
    def focused_folder(self):
        t = self.last_term if self.last_term in self.all_terminals() else self.main_term
        return self.cwd_of(t)

    def new_agent(self, kind=None):
        self.agents.spawn(self.focused_folder(), kind)

    def show_bibles(self, project=None):
        """Every bible's map (or one project's), decrypted, in a floating window; q closes it."""
        line = 'CHIRAL_BIBLE_COLOUR=1 %s -m chiral.bible list %s | less -R' % (
            shlex.quote(sys.executable), shlex.quote(project) if project else '')
        sub = self.new_sub('%s_bible' % project if project else 'bibles', argv=['/bin/bash', '-c', line],
                           cwd=os.path.expanduser('~'), app_mode=True)
        return sub

    # ---------- top-bar agent icons: install, sign in / set up, or open ----------
    def _ask(self, title, text, ok='Continue'):
        dlg = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.NONE, text=title)
        dlg.format_secondary_markup(text)
        dlg.add_button('Cancel', Gtk.ResponseType.CANCEL)
        dlg.add_button(ok, Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        answer = dlg.run()
        dlg.destroy()
        return answer == Gtk.ResponseType.OK

    def _run_setup(self, title, command, then=None):
        """Run a setup command in a floating terminal through an interactive bash (nvm etc. loaded)."""
        script = ('%s; st=$?; echo; if [ $st -eq 0 ]; then echo "[chiral] done."; else echo "[chiral] failed (exit $st)."; fi; '
                  'printf "Press Enter to close."; read _' % command)
        argv = ['/bin/bash', '--rcfile', self.runtime.rc, '-i', '-c', script]
        sub = self.new_sub(title, argv=argv, cwd=os.path.expanduser('~'), app_mode=True,
                           on_exit=lambda _st: GLib.timeout_add(300, lambda: (then() if then else None, False)[1]))
        aw, ah = self.workspace_size()
        sub.place(int(aw * 0.2), 40, int(aw * 0.6), int(ah * 0.55))

    def agent_chip_clicked(self, kind):
        from . import agent_status as ast
        chip = self.aware.agent_chips.chips[kind]
        spec = ast.SPECS[kind]
        phase = chip.phase()
        refresh = lambda: self.aware.agent_chips.refresh(find_tools=True)
        if phase == 'unknown':
            self.toast('checking %s…' % spec['label'])
            return
        if phase == 'ready':
            if kind == 'local':
                self.cfg['claude']['local_model'] = chip.state.get('model', '')
            self.new_agent(kind)
            return
        if phase == 'missing':
            if self._ask('%s is not installed. Install it now?' % ('Ollama (Local AI)' if kind == 'local' else spec['label']),
                         'Chiral will run this in a floating terminal, where you can watch it'
                         '%s:\n\n<tt>%s</tt>' % (' and type your password' if kind == 'local' else '',
                                                   GLib.markup_escape_text(spec['install'])), ok='Install'):
                self._run_setup('install %s' % spec['label'].lower(), spec['install'], then=refresh)
            return
        # installed but not ready
        if kind != 'local':
            if self._ask('Sign in to %s?' % spec['label'],
                         '%s\nChiral runs <tt>%s</tt> in a floating terminal. Once you are signed in, %s is ready '
                         'to use as an AI agent.' % (spec['login_note'], spec['login'], spec['label']), ok='Sign in'):
                self._run_setup('sign in: %s' % spec['label'].lower(), spec['login'], then=refresh)
            return
        self._setup_local(chip.state, refresh)

    def _setup_local(self, state, refresh):
        from . import agent_status as ast
        tool = (self.aware.agent_chips.tools or {}).get('ollama') or 'ollama'
        if not state.get('server'):
            if not self._ask('Start the Local AI server?', 'Chiral starts <tt>ollama serve</tt> in the background. '
                             'It keeps running until you log out.', ok='Start'):
                return
            try:
                subprocess.Popen([tool, 'serve'], start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as e:
                self.toast('could not start ollama: %s' % e)
                return
            self.toast('starting the Local AI server…')
            GLib.timeout_add(2500, lambda: (refresh(), False)[1])
            if state.get('models'):
                return
        model = self._choose_model(ast.LOCAL_MODELS)
        if not model:
            return

        def done():
            self.cfg['claude']['local_model'] = model
            try:
                self.last_saved_settings = config.save(self.cfg)
            except OSError:
                pass
            refresh()
        self._run_setup('download %s' % model, '%s pull %s' % (shlex.quote(tool), shlex.quote(model)), then=done)

    def _choose_model(self, models):
        dlg = Gtk.Dialog(title='Choose a local model', transient_for=self, modal=True)
        dlg.add_button('Cancel', Gtk.ResponseType.CANCEL)
        dlg.add_button('Download', Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(8)
        for side in ('start', 'end', 'top', 'bottom'):
            getattr(box, 'set_margin_' + side)(14)
        box.pack_start(Gtk.Label(label='Pick a model to download and run on this computer.', xalign=0), False, False, 0)
        combo = Gtk.ComboBoxText.new_with_entry()
        for name, desc in models:
            combo.append(name, desc)
        combo.set_active(0)
        box.pack_start(combo, False, False, 0)
        hint = Gtk.Label(label='Or type any model name from ollama.com/library.', xalign=0)
        hint.get_style_context().add_class('dim-label')
        box.pack_start(hint, False, False, 0)
        dlg.show_all()
        answer = dlg.run()
        name = combo.get_active_id() or combo.get_child().get_text().split(' ')[0].strip()
        dlg.destroy()
        return name if answer == Gtk.ResponseType.OK and name else None

    def ask_claude(self, text):
        self.agents.send(text)

    def explain_last(self):
        self.agents.explain()

    def _terminal_for_win(self, win_id):
        if win_id == 0:
            return self.main_term, 'the main terminal'
        for c in self.columns:
            if c.sid == win_id:
                return c.term, 'column %d' % c.number()
        for s in self.subs:
            if s.sid == win_id:
                return s.term, 'window %d (%s)' % (self.sub_number(s), s.title)
        return None, 'a closed window'

    def _snapshot(self, term):
        try:
            _col, row = term.get_cursor_position()
            start = max(0, row - CONTEXT_LINES)
            text = term.get_text_range(start, 0, row, term.get_column_count(), None, None)[0]
        except (TypeError, GLib.Error):
            text = term.get_text(None, None)[0] if term else ''
        lines = [l.rstrip() for l in (text or '').splitlines()]
        while lines and not lines[-1]:
            lines.pop()
        return '\n'.join(lines[-CONTEXT_LINES:])

    @staticmethod
    def live_cwd(term):
        """The folder the terminal's shell is in right now, straight from the system."""
        try:
            return os.readlink('/proc/%d/cwd' % term.chiral_pid) if term.chiral_pid else None
        except OSError:
            return None

    def cwd_of(self, term):
        live = self.live_cwd(term)
        if live and os.path.isdir(live):
            return live
        return term.chiral_sub.cwd if term.chiral_sub else self.cwd

    def _poll_events(self):
        events = self.runtime.read_events()
        for win_id, status, cwd, command in events:
            places.visit(cwd)                       # Alt+Shift+→ lists the folders you were in
            if win_id == 0 and os.path.isdir(cwd):
                self.cwd = cwd
            for s in self.subs:
                if s.sid == win_id and os.path.isdir(cwd):
                    s.cwd = cwd
            term, label = self._terminal_for_win(win_id)
            output = self._snapshot(term) if term and status != 0 else ''
            entry = '## %s: `%s` → exit %d (in %s)\n' % (label, command, status, cwd)
            if output:
                entry += '```\n%s\n```\n' % output
            self.context = (self.context + [entry])[-CONTEXT_ENTRIES:]
            try:
                with open(self.runtime.context, 'w') as f:
                    f.write('# Recent terminal activity (newest last)\n\n' + '\n'.join(self.context))
            except OSError:
                pass
            self.agents.on_command(label, status, command)
        if events:                          # a command finished: folder or git state may have changed
            t = self.last_term if self.last_term in self.all_terminals() else self.main_term
            self.aware.follow(self.cwd_of(t))
            self.aware.refresh()
        return True

    # ---------- command bar entries ----------
    def commands(self):
        cmds = [
            ('AI agent', self.new_agent),              # the default agent in a floating window, watching your terminals
            ('AI agent: claude', lambda: self.new_agent('claude')),
            ('AI agent: codex', lambda: self.new_agent('codex')),
            ('AI agent: local (ollama)', lambda: self.new_agent('local')),
            ('bibles: every class-name map', self.show_bibles),
            ('new terminal window', self.new_shell),
            ('new split on the right (Shift+→)', self.add_column),
            ('new split on the left', lambda: self.add_column(side='left')),
            ('close the last split (Shift+←)', self.close_outer_split),
            ('close a split (Ctrl+Shift+W)', self.remove_column),
            ('file tree (Alt+Shift+←)', lambda: self.show_panel('tree')),
            ('places: favorites and recent folders (Alt+Shift+→)', lambda: self.show_panel('places')),
            ('keyboard shortcuts (Ctrl+H)', lambda: self.toggle_keysheet(True)),
            ('android screen (scrcpy, phone on adb)', self.open_android),
            ('windows', lambda: self.show_panel('bar')),
            ('explain last failure (AI agent)', self.explain_last),
            ('settings', self.open_settings),
            ('settings: appearance (themes, accent, strands)', lambda: self.open_settings('appearance')),
            ('settings: font', lambda: self.open_settings('font')),
            ('settings: behavior', lambda: self.open_settings('behavior')),
            ('settings: AI agents', lambda: self.open_settings('agents')),
            ('settings: keys', lambda: self.open_settings('keys')),
            ('settings file (text)', self.open_settings_file),
            ('restart chiral (new version, keeps your windows and folders)', lambda: self.app.request_restart(self)),
            ('tile windows', self.tile),
            ('hide all windows', self.hide_all),
            ('show all windows', self.show_all_subs),
            ('open folder in nautilus', lambda: self.nautilus(self.cwd)),
            ('awareness bar: show / hide', lambda: self.set_flag('awareness', not self.cfg.get('awareness', True))),
            ('hex view of a file…', lambda: (self.show_panel('tree'), self.toast('select a file, press x'))),
        ]
        for name in bible.projects():
            cmds.append(('bible: %s_bible' % name, lambda n=name: self.show_bibles(n)))
        for name in ('strands', 'off'):
            cmds.append(('background: ' + name, lambda n=name: self.set_setting('background', n)))
        for name in themes.ANIMATION_MS:
            cmds.append(('animations: ' + name, lambda n=name: self.set_setting('animations', n)))
        return cmds

    # ---------- focus ring ----------
    def focus_ring(self):
        """Everything Ctrl+←/→ can reach, left to right: tree, main, floating windows, columns."""
        ring = []
        if self.panel_open('tree'):
            ring.append(('tree', 'file tree'))
        for c in self.columns:
            if getattr(c, 'side', 'right') == 'left':
                ring.append((c.term, 'split %d' % c.number()))
        ring.append((self.main_term, 'main terminal'))
        for s in self.subs:
            if s.get_visible():
                ring.append((s.focus_widget(), '%d  %s' % (self.sub_number(s), s.title)))
        for c in self.columns:
            if getattr(c, 'side', 'right') != 'left':
                ring.append((c.term, 'split %d' % c.number()))
        return ring

    def cycle_focus(self, step):
        ring = self.focus_ring()
        focus = self.get_focus()
        current = 0
        for i, (target, _name) in enumerate(ring):
            if target is focus or (target == 'tree' and self.tree.view.has_focus()):
                current = i
                break
        target, name = ring[(current + step) % len(ring)]
        if target == 'tree':
            self.hover_open.discard('tree')          # keyboard focus keeps it open
            self.tree.focus()
        elif target.chiral_sub:
            self.focus_sub(target.chiral_sub)
        else:
            target.grab_focus()
        if len(ring) > 1:
            self.toast_widget.show_text(name, seconds=0.9)
            self._keep_panels_on_top()

    def toast(self, text):
        self.toast_widget.show_text(text)
        self._keep_panels_on_top()
