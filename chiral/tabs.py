"""The tab strip: a fixed vertical panel with a live thumbnail of every tab in this window.

A tab is a whole instance inside the window: its own terminals, splits, floating windows, folder and
colours. Each thumbnail is that tab drawn small, in its own theme, kept live while its text changes. Click
one to switch to it; the "+" tile below them opens a new tab. Hover a thumbnail for its × (or middle-click
it) to close the tab. Ctrl+PageUp / Ctrl+PageDown step through the tabs.
tab_panel = "right" (default), "left" or "off".
"""
import time

import cairo
from gi.repository import GLib, Gdk, Gtk, Pango, PangoCairo

WIDTH = 132
PAD = 10
LABEL_H = 18
GAP = 8
CLOSE_R = 8          # the × button's radius, top-right of a hovered thumbnail
TICK_MS = 200        # live: a changing tab's thumbnail is redrawn up to 5 times a second
STALE_S = 5.0        # ... and every tab's now and then (strands, theme changes)

_thumbs = {}         # tab -> {'surface', 'size', 'at'}


def _rgb(hex_color):
    c = Gdk.RGBA()
    c.parse(hex_color)
    return c.red, c.green, c.blue


def _round_rect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -1.5708, 0)
    cr.arc(x + w - r, y + h - r, r, 0, 1.5708)
    cr.arc(x + r, y + h - r, r, 1.5708, 3.1416)
    cr.arc(x + r, y + r, r, 3.1416, 4.7124)
    cr.close_path()


def forget(tab):
    _thumbs.pop(tab, None)


def _offset(widget, ancestor):
    """widget's top-left inside ancestor, from allocations (works for a hidden tab too)."""
    a, b = widget.get_allocation(), ancestor.get_allocation()
    return a.x - b.x, a.y - b.y


def _draw_term(win, t, cr, x, y):
    """The terminal's own picture (background, strands, text); on CRT themes the flat one, without the glass."""
    w, h = t.get_allocated_width(), t.get_allocated_height()
    if w < 2 or h < 2 or not t.get_realized():
        return
    cr.save()
    cr.translate(x, y)
    cr.rectangle(0, 0, w, h)
    cr.clip()
    crt = getattr(t, 'chiral_crt', None)
    if crt is not None:
        crt.inner = True
    try:
        t.draw(cr)
    except Exception:                   # a thumbnail must never break the window
        pass
    finally:
        if crt is not None:
            crt.inner = False
        cr.restore()


def thumbnail(win, tab, w, h):
    """A w × h picture of the tab's terminal area: its tiles, splits and floating windows, in its colours."""
    now = time.monotonic()
    c = _thumbs.get(tab)
    if c and c['size'] == (w, h) and not tab.dirty and now - c['at'] < STALE_S:
        return c['surface']
    if c and c['size'] == (w, h) and now - c['at'] < TICK_MS / 1000 * 0.9:
        return c['surface']             # changing fast: at most 5 pictures a second
    area = win.overlay
    aw = max(1, area.get_allocated_width())
    get = lambda attr: win.tab_value(tab, attr)
    theme, accent = get('theme'), get('accent')
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    cr = cairo.Context(surface)
    cr.set_source_rgb(*_rgb(theme['bg']))
    cr.paint()
    cr.scale(w / aw, w / aw)
    # the terminals paint with the window's colours: lend it this tab's while drawing
    saved = (win.cfg, win.theme, win.accent)
    win.cfg, win.theme, win.accent = get('cfg'), theme, accent
    try:
        tiles = get('tiles')
        sx, sy = _offset(win.tab_stack, area)
        main = get('main_term')
        fx, fy = _offset(get('main_frame'), tiles)   # the frame has its own window: the terminal sits in it
        ta = main.get_allocation()
        _draw_term(win, main, cr, sx + fx + ta.x, sy + fy + ta.y)
        for col in get('columns'):
            px, py = _offset(col.slot, tiles)
            fa, ta = col.frame.get_allocation(), col.term.get_allocation()
            _draw_term(win, col.term, cr, sx + px + fa.x + ta.x, sy + py + fa.y + ta.y)
        cr.set_source_rgb(*_rgb(accent))
        for s in get('subs'):
            if not s.get_visible():
                continue
            ta = s.term.get_allocation()
            x, y = max(0, s.x), s.y
            cr.set_source_rgb(*_rgb(theme['pane']))
            cr.rectangle(x, y, s.w, s.h)
            cr.fill()
            _draw_term(win, s.term, cr, x + ta.x, y + ta.y)
            cr.set_source_rgb(*_rgb(accent))
            cr.set_line_width(aw / w * 1.2)
            cr.rectangle(x, y, s.w, s.h)
            cr.stroke()
    finally:
        win.cfg, win.theme, win.accent = saved
    _thumbs[tab] = {'surface': surface, 'size': (w, h), 'at': now}
    tab.dirty = False
    return surface


class TabStrip(Gtk.ScrolledWindow):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_size_request(WIDTH, -1)
        self.area = Gtk.DrawingArea()
        self.area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.POINTER_MOTION_MASK
                             | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.area.set_has_tooltip(True)
        self.area.connect('draw', self._draw)
        self.area.connect('button-press-event', self._on_press)
        self.area.connect('motion-notify-event', self._on_motion)
        self.area.connect('leave-notify-event', lambda *_: self._hover_at(None, None))
        self.area.connect('query-tooltip', self._on_tooltip)
        self.add(self.area)
        self.area.show()
        self.hits = []                   # [(x0, y0, x1, y1, tab or 'new')]
        self.close_spots = {}            # tab -> (cx, cy) of its × button
        self.hover = None
        self.hover_close = False
        self._ticks = 0
        GLib.timeout_add(TICK_MS, self._tick)

    # --- updates ---
    def _tick(self):
        if self.win.in_destruction():
            return False
        self._ticks += 1
        if not (self.get_visible() and self.get_mapped()):
            return True
        # live: redraw while a tab's text changes; now and then anyway (strands, settings)
        stale = self._ticks % int(STALE_S * 1000 / TICK_MS) == 0
        if stale or any(t.dirty for t in self.win.tabs):
            self.area.queue_draw()
        return True

    # --- drawing ---
    def _label(self, cr, text, x, y, w, rgb, bold=False, size=8):
        layout = PangoCairo.create_layout(cr)
        fd = Pango.FontDescription.from_string('%s %s%d' % (self.win.cfg['font'].get('family', 'Monospace'),
                                                            'Bold ' if bold else '', size))
        layout.set_font_description(fd)
        layout.set_width(int(w * Pango.SCALE))
        layout.set_ellipsize(Pango.EllipsizeMode.END)
        layout.set_text(text, -1)
        cr.set_source_rgb(*rgb)
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, layout)
        return layout.get_pixel_size()

    def _thumb_size(self, tw):
        area = self.win.overlay
        aw, ah = area.get_allocated_width(), area.get_allocated_height()
        ratio = ah / aw if aw > 50 and ah > 50 else 0.62
        return tw, max(40, min(int(tw * ratio), int(tw * 1.2)))

    def _draw(self, area, cr):
        win = self.win
        th = win.theme
        pane, line, fg, dim = _rgb(th['pane']), _rgb(th['line']), _rgb(th['fg']), _rgb(th['dim'])
        acc = _rgb(win.accent)
        width = area.get_allocated_width()
        cr.set_source_rgb(*pane)
        cr.paint()
        edge = 0.5 if win.cfg.get('tab_panel', 'right') == 'right' else width - 0.5
        cr.set_source_rgb(*line)
        cr.set_line_width(1)
        cr.move_to(edge, 0)
        cr.line_to(edge, area.get_allocated_height())
        cr.stroke()

        tw, h = self._thumb_size(width - 2 * PAD)
        y = PAD
        self.hits, self.close_spots = [], {}
        for n, tab in enumerate(win.tabs, 1):
            current = tab is win.tab
            tab_accent = _rgb(win.tab_value(tab, 'accent'))
            surface = thumbnail(win, tab, tw, h)
            cr.save()
            _round_rect(cr, PAD, y, tw, h, 5)
            cr.clip()
            cr.set_source_surface(surface, PAD, y)
            cr.paint()
            if not current:                     # the other tabs a little dimmer
                cr.set_source_rgba(*pane, 0.25)
                cr.paint()
            cr.restore()
            _round_rect(cr, PAD - 0.5, y - 0.5, tw + 1, h + 1, 5.5)
            cr.set_source_rgb(*(tab_accent if current or self.hover is tab else line))
            cr.set_line_width(2.4 if current else 1.4 if self.hover is tab else 1)
            cr.stroke()
            if self.hover is tab and len(win.tabs) > 1:        # its × to close it
                cx, cy = PAD + tw - CLOSE_R - 3, y + CLOSE_R + 3
                self.close_spots[tab] = (cx, cy)
                cr.arc(cx, cy, CLOSE_R, 0, 6.2832)
                cr.set_source_rgb(*(acc if self.hover_close else pane))
                cr.fill_preserve()
                cr.set_source_rgb(*line)
                cr.set_line_width(1)
                cr.stroke()
                cr.set_source_rgb(*(_rgb(th['bg']) if self.hover_close else fg))
                cr.set_line_width(1.4)
                d = CLOSE_R * 0.4
                cr.move_to(cx - d, cy - d)
                cr.line_to(cx + d, cy + d)
                cr.move_to(cx + d, cy - d)
                cr.line_to(cx - d, cy + d)
                cr.stroke()
            top = y
            y += h + 3
            self._label(cr, '%d  %s' % (n, tab.name or '~'), PAD + 2, y, tw - 4,
                        fg if current else dim, bold=current)
            y += LABEL_H
            self.hits.append((PAD, top, PAD + tw, y, tab))
            y += GAP

        # "+": a new tab, the same size as a thumbnail
        hot = self.hover == 'new'
        _round_rect(cr, PAD + 0.5, y + 0.5, tw - 1, h - 1, 5)
        if hot:
            cr.set_source_rgba(*acc, 0.12)
            cr.fill_preserve()
        cr.set_source_rgb(*(acc if hot else line))
        cr.set_line_width(1.2)
        cr.set_dash([4, 3])
        cr.stroke()
        cr.set_dash([])
        cx, cy, arm = PAD + tw / 2, y + h / 2, min(tw, h) * 0.16
        cr.set_source_rgb(*(acc if hot else dim))
        cr.set_line_width(3)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(cx - arm, cy)
        cr.line_to(cx + arm, cy)
        cr.move_to(cx, cy - arm)
        cr.line_to(cx, cy + arm)
        cr.stroke()
        self.hits.append((PAD, y, PAD + tw, y + h, 'new'))
        y += h + PAD
        if area.get_size_request()[1] != y:
            area.set_size_request(-1, y)
        return False

    # --- input ---
    def _at(self, x, y):
        return next((what for x0, y0, x1, y1, what in self.hits if x0 <= x < x1 and y0 <= y < y1), None)

    def _on_close(self, tab, x, y):
        spot = self.close_spots.get(tab)
        return bool(spot) and (x - spot[0]) ** 2 + (y - spot[1]) ** 2 <= (CLOSE_R + 2) ** 2

    def _hover_at(self, x, y):
        what = self._at(x, y) if x is not None else None
        on_close = what is not None and what != 'new' and self._on_close(what, x, y)
        if what is not self.hover or on_close != self.hover_close:
            self.hover, self.hover_close = what, on_close
            self.area.queue_draw()
        return False

    def _on_motion(self, _area, ev):
        return self._hover_at(ev.x, ev.y)

    def _on_tooltip(self, _area, x, y, _kbd, tip):
        what = self._at(x, y)
        if what == 'new':
            tip.set_text('New tab')
        elif what is not None:
            n = self.win.tabs.index(what) + 1
            cwd = self.win.tab_value(what, 'cwd')
            t = self.win.tab_value(what, 'last_term') or self.win.tab_value(what, 'main_term')
            folder = self.win.cwd_of(t) or cwd or ''
            tip.set_text('Tab %d · %s%s' % (n, folder, '' if what is self.win.tab else
                                            '\nclick to switch · middle-click closes'))
        else:
            return False
        return True

    def _on_press(self, _area, ev):
        what = self._at(ev.x, ev.y)
        if what is None:
            return False
        if what == 'new':
            if ev.button == 1:
                self.win.new_tab()
            return True
        if ev.button == 2 or (ev.button == 1 and self._on_close(what, ev.x, ev.y)):
            self.win.close_tab(what)
        elif ev.button == 1:
            self.win.switch_tab(what)
        return True
