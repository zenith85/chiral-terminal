"""Ctrl+H: a sheet with drawings of every Chiral key, in the window's theme. Esc, Ctrl+H or a click closes it.

The system: Shift + arrows drive the terminal station (splits, command bar, windows); Alt+Shift + arrows
open places (folder tree on the left, favorites and recent folders on the right).
"""
import math

from gi.repository import Gdk, Gtk, Pango, PangoCairo

W, H = 940, 640          # drawing size; scaled down to fit small windows


def _rgb(hex_color):
    h = hex_color.lstrip('#')
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _round_rect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class KeySheet(Gtk.EventBox):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.set_can_focus(True)
        self.set_halign(Gtk.Align.FILL)
        self.set_valign(Gtk.Align.FILL)
        self.area = Gtk.DrawingArea()
        self.area.connect('draw', self._draw)
        self.area.show()
        self.add(self.area)
        self.connect('button-press-event', lambda *_: (self.win.toggle_keysheet(False), True)[1])

    # --- drawing helpers ---
    def _text(self, cr, x, y, markup, size=11, color=None, align='left', bold=False, width=None):
        layout = PangoCairo.create_layout(cr)
        desc = Pango.FontDescription.from_string('%s %s%d' % (self.family, 'Bold ' if bold else '', size))
        layout.set_font_description(desc)
        layout.set_text(markup, -1)
        if width:
            layout.set_width(int(width * Pango.SCALE))
            layout.set_wrap(Pango.WrapMode.WORD)
            layout.set_alignment({'left': Pango.Alignment.LEFT, 'center': Pango.Alignment.CENTER,
                                  'right': Pango.Alignment.RIGHT}[align])
        w, h = layout.get_pixel_size()
        if not width:
            x = {'left': x, 'center': x - w / 2, 'right': x - w}[align]
        elif align == 'center':
            x = x - width / 2
        cr.set_source_rgb(*(color or self.fg))
        cr.move_to(x, y)
        PangoCairo.show_layout(cr, layout)
        return w, h

    def _key(self, cr, x, y, label, w=None, accent=False, center=True):
        """A keycap; (x, y) is its centre when center, else its left middle. Returns its width."""
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(Pango.FontDescription.from_string('%s Bold 11' % self.family))
        layout.set_text(label, -1)
        tw, th = layout.get_pixel_size()
        w = max(w or 0, tw + 18, 30)
        h = 28
        left = x - w / 2 if center else x
        _round_rect(cr, left, y - h / 2 + 2, w, h, 6)          # the key's shadow
        cr.set_source_rgb(*self.line)
        cr.fill()
        _round_rect(cr, left, y - h / 2, w, h, 6)
        cr.set_source_rgb(*(self.acc if accent else self.hdr))
        cr.fill_preserve()
        cr.set_source_rgb(*(self.acc if accent else self.line))
        cr.set_line_width(1)
        cr.stroke()
        cr.set_source_rgb(*(self.bg if accent else self.fg))
        cr.move_to(left + (w - tw) / 2, y - th / 2)
        PangoCairo.show_layout(cr, layout)
        return w

    def _screen(self, cr, x, y, w, h):
        _round_rect(cr, x, y, w, h, 6)
        cr.set_source_rgb(*self.bg)
        cr.fill_preserve()
        cr.set_source_rgb(*self.dim)
        cr.set_line_width(1.5)
        cr.stroke()
        cr.set_source_rgb(*self.dim)                           # a few lines of "text"
        for i, lw in enumerate((0.55, 0.35, 0.7, 0.25)):
            cr.rectangle(x + 0.32 * w, y + 14 + i * 12, (0.36 * w) * lw, 3)
        cr.fill()

    def _arrow(self, cr, x1, y1, x2, y2):
        cr.set_source_rgb(*self.dim)
        cr.set_line_width(1.2)
        cr.set_dash([3, 3])
        cr.move_to(x1, y1)
        cr.line_to(x2, y2)
        cr.stroke()
        cr.set_dash([])

    # --- the two arrow diagrams ---
    def _diagram(self, cr, ox, oy, mods, title, parts):
        """mods: keycaps to hold; parts: {'left'|'right'|'up'|'down': (label, draw_fn or None)}."""
        pw, ph = 420, 330
        _round_rect(cr, ox, oy, pw, ph, 10)
        cr.set_source_rgb(*self.hdr)
        cr.fill()
        x = ox + 16
        for i, m in enumerate(mods):
            if i:
                self._text(cr, x + 4, oy + 16, '+', size=12, color=self.dim)
                x += 18
            x += self._key(cr, x, oy + 26, m, center=False, accent=True) + 4
        self._text(cr, x + 8, oy + 16, '+ arrows', size=11, color=self.dim)
        self._text(cr, ox + pw - 16, oy + 17, title, size=11, color=self.acc, align='right', bold=True)

        sx, sy, sw, sh = ox + 130, oy + 120, 160, 100          # the terminal station
        self._screen(cr, sx, sy, sw, sh)
        cx = sx + sw / 2
        spots = {
            'up': (cx, oy + 72, '↑'), 'down': (cx, oy + ph - 52, '↓'),
            'left': (ox + 42, sy + sh / 2, '←'), 'right': (ox + pw - 42, sy + sh / 2, '→'),
        }
        for side, (kx, ky, glyph) in spots.items():
            label, draw = parts.get(side, (None, None))
            free = label is None
            self._key(cr, kx, ky, glyph, w=34, accent=False)
            if draw and not free:
                draw(cr, sx, sy, sw, sh)
            text = label or 'free'
            color = self.dim if free else self.fg
            if side == 'up':
                self._arrow(cr, kx, ky + 15, kx, sy - 2)
                self._text(cr, kx + 26, ky - 9, text, color=color)
            elif side == 'down':
                self._arrow(cr, kx, sy + sh + 2, kx, ky - 15)
                self._text(cr, kx + 26, ky - 9, text, color=color)
            elif side == 'left':
                self._arrow(cr, kx + 18, ky, sx - 4, ky)
                self._text(cr, kx, ky + 22, text, color=color, align='center', width=110)
            else:
                self._arrow(cr, sx + sw + 4, ky, kx - 18, ky)
                self._text(cr, kx, ky + 22, text, color=color, align='center', width=110)

    # little pictures inside the station
    def _split_close(self, cr, x, y, w, h):
        """A crossed-out split on the right: Shift+← takes it away."""
        sx, sw = x + w - 4 - w * 0.24, w * 0.24
        cr.set_source_rgb(*self.acc)
        cr.set_line_width(1.2)
        cr.set_dash([3, 3])
        cr.rectangle(sx, y + 4, sw, h - 8)
        cr.stroke()
        cr.set_dash([])
        cr.move_to(sx + 6, y + h / 2 - 8)
        cr.line_to(sx + sw - 6, y + h / 2 + 8)
        cr.move_to(sx + sw - 6, y + h / 2 - 8)
        cr.line_to(sx + 6, y + h / 2 + 8)
        cr.stroke()

    def _split_right(self, cr, x, y, w, h):
        self._ghost(cr, x + w - 4 - w * 0.24, y + 4, w * 0.24, h - 8)

    def _ghost(self, cr, x, y, w, h):
        cr.rectangle(x, y, w, h)
        cr.set_source_rgba(*self.acc, 0.22)
        cr.fill_preserve()
        cr.set_source_rgb(*self.acc)
        cr.set_line_width(1.2)
        cr.stroke()

    def _bar_top(self, cr, x, y, w, h):
        cr.rectangle(x + w * 0.2, y + 4, w * 0.6, 9)
        cr.set_source_rgb(*self.acc)
        cr.fill()

    def _bar_bottom(self, cr, x, y, w, h):
        for i in range(3):
            cr.rectangle(x + w * 0.22 + i * w * 0.2, y + h - 13, w * 0.16, 9)
        cr.set_source_rgb(*self.acc)
        cr.fill()

    def _tree(self, cr, x, y, w, h):
        self._ghost(cr, x + 4, y + 4, w * 0.26, h - 8)
        cr.set_source_rgb(*self.acc)
        cr.set_line_width(1.2)
        for i, indent in enumerate((0, 8, 8, 16, 0)):
            yy = y + 16 + i * 15
            cr.move_to(x + 10 + indent, yy)
            cr.line_to(x + 10 + indent + 16, yy)
        cr.stroke()

    def _places(self, cr, x, y, w, h):
        px = x + w - 4 - w * 0.3
        self._ghost(cr, px, y + 4, w * 0.3, h - 8)
        self._text(cr, px + 6, y + 8, '★', size=10, color=self.acc)
        cr.set_source_rgb(*self.acc)
        for i in range(4):
            cr.rectangle(px + 8, y + 32 + i * 14, w * 0.3 - 16, 3)
        cr.fill()

    # --- lists at the bottom ---
    def _list(self, cr, x, y, title, rows):
        self._text(cr, x, y, title, size=11, color=self.acc, bold=True)
        y += 30
        for keys, what in rows:
            kx = x
            for i, k in enumerate(keys):
                if i:
                    kx += 4
                kx += self._key(cr, kx, y + 9, k, center=False)
            self._text(cr, x + 104, y + 1, what, size=10)
            y += 34

    def _draw(self, area, cr):
        th, acc = self.win.theme, self.win.accent
        self.fg, self.bg, self.dim = _rgb(th['fg']), _rgb(th['bg']), _rgb(th['dim'])
        self.hdr, self.line, self.pane, self.acc = _rgb(th['hdr']), _rgb(th['line']), _rgb(th['pane']), _rgb(acc)
        self.family = self.win.cfg['font'].get('family', 'Monospace')
        aw, ah = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgba(0, 0, 0, 0.55)                     # dim what is behind
        cr.paint()
        scale = min(1.0, (aw - 24) / W, (ah - 24) / H)
        cr.translate((aw - W * scale) / 2, (ah - H * scale) / 2)
        cr.scale(scale, scale)

        _round_rect(cr, 0, 0, W, H, 14)
        cr.set_source_rgb(*self.pane)
        cr.fill_preserve()
        cr.set_source_rgb(*self.line)
        cr.set_line_width(1.5)
        cr.stroke()
        self._text(cr, 30, 22, 'Chiral keys', size=16, bold=True)
        self._text(cr, W - 30, 28, 'Ctrl+H or Esc closes', size=10, color=self.dim, align='right')

        self._diagram(cr, 30, 64, ['Shift'], 'the station', {
            'left': ('close the last split', self._split_close),
            'right': ('new split', self._split_right),
            'up': ('command bar', self._bar_top),
            'down': ('floating windows', self._bar_bottom),
        })
        self._diagram(cr, W - 30 - 420, 64, ['Alt', 'Shift'], 'places', {
            'left': ('folder tree', self._tree),
            'right': ('favorites & recent folders', self._places),
        })

        y = 420
        self._list(cr, 30, y, 'Ctrl + Shift', [
            (['T'], 'new floating terminal'),
            (['W'], 'close window / split'),
            (['E'], 'agent explains failure'),
            (['C', 'V'], 'copy / paste'),
        ])
        self._list(cr, 330, y, 'Ctrl', [
            (['←', '→'], 'move focus'),
            (['+', '−', '0'], 'font size'),
            (['H'], 'this sheet'),
            (['Tab'], 'picture ↔ hex tab'),
        ])
        self._list(cr, 630, y, 'Mouse & more', [
            (['Drop'], 'folder on agent → path'),
            (['Esc'], 'close panels'),
            (['Shift', '◎'], 'resize window (wheel)'),
            (['Ctrl', '◎'], 'zoom terminal (wheel)'),
        ])
        return True
