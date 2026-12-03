"""The Chiral Terminal logo, small, in the top bar, with an occasional glitch.

The mark: two hooked chevrons, the same shape turned half a turn (a chiral pair), around a ">_" prompt.
The word CHIRAL is drawn as blocky shapes, not a font, so it looks the same everywhere. The mark is the
brand cyan; CRT themes draw it in their own phosphor colour. Every few seconds a short burst plays:
colour-split copies, shifted slices and a flicker of swapped letters. With animations = "off" it stays still.

While an AI agent with faith in the bible is open in the window, a golden angel's halo floats above the
mark, gently bobbing and glowing.
"""
import math
import random
import time

from gi.repository import GLib, Gdk, Gtk

WORD = 'CHIRAL'
GLITCH_CHARS = '_/█'
FRAME_MS = 45
BURST_FRAMES = (6, 11)
PAUSE_MS = (2600, 6500)
SPLIT_A = (0.94, 0.32, 0.36)     # red-ish copy
SPLIT_B = (0.30, 0.85, 0.92)     # cyan copy
CYAN = (0x4c / 255, 0xf4 / 255, 0xc3 / 255)
HALO = (1.0, 0.84, 0.36)         # gold
HALO_MS = 50
HALO_PERIOD_S = 2.4              # one bob up and down

# The mark, in units of its height (width MARK_W). The upper hook; the lower one is it turned 180°.
MARK_W = 1.2
HOOK = [(0.457, 0.0), (0.877, 0.0), (0.690, 0.212), (0.510, 0.212),   # the top bar
        (0.252, 0.5), (0.440, 0.745), (0.188, 0.745), (0.0, 0.5)]      # the "<" arm
PROMPT_STROKE = 0.068

# Letters on a cap-height-1 grid: (width, [polygons]). S = stroke.
S = 0.27


def _rect(x, y, w, h):
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def _glyphs():
    a_w, d = 1.3, 0.36                                  # A: width, leg thickness (horizontal)
    slope = 0.36 * a_w
    apex = 1 - (a_w / 2 - d) / slope

    def inner(y):
        return slope * (1 - y) + d, a_w - slope * (1 - y) - d
    bar_top, bar_bot = 0.6, 0.8
    l1, r1 = inner(bar_top)
    l2, r2 = inner(bar_bot)
    l3, r3 = inner(1)
    return {
        'C': (1.25, [_rect(0, 0, 1.25, S), _rect(0, 1 - S, 1.25, S), _rect(0, 0, S, 1)]),
        'H': (1.2, [_rect(0, 0, S, 1), _rect(1.2 - S, 0, S, 1), _rect(0, 0.5 - S / 2, 1.2, S)]),
        'I': (S + 0.04, [_rect(0, 0, S + 0.04, 1)]),
        'R': (1.2, [_rect(0, 0, S, 1), _rect(0, 0, 1.2, S), _rect(1.2 - S, 0, S, 0.64),
                    _rect(0, 0.44, 1.2, 0.2),                  # a thinner middle bar keeps the bowl open
                    [(0.5, 0.64), (0.5 + S * 1.2, 0.64), (1.2, 1), (1.2 - S * 1.2, 1)]]),
        # A: the outer shape, then the counter and the gap under the bar, wound the other way (holes)
        'A': (a_w, [[(0, 1), (slope, 0), (a_w - slope, 0), (a_w, 1)],
                    [(a_w / 2, apex), (l1, bar_top), (r1, bar_top)],
                    [(l2, bar_bot), (l3, 1), (r3, 1), (r2, bar_bot)]]),
        'L': (1.05, [_rect(0, 0, S, 1), _rect(0, 1 - S, 1.05, S)]),
        '_': (1.1, [_rect(0, 1 - S, 1.1, S)]),
        '/': (0.9, [[(0.9 - S, 0), (0.9, 0), (S, 1), (0, 1)]]),
        '█': (1.1, [_rect(0, 0, 1.1, 1)]),
    }


GLYPHS = _glyphs()
GAP = 0.24
DRAW_H = 22          # the logo's height in the top bar (it is centred when the bar is taller)


def word_width(word):
    return sum(GLYPHS[c][0] for c in word) + GAP * (len(word) - 1)


def mark_path(cr, x, y, h):
    """Both hooks as one path (fill it); the mark is MARK_W * h wide."""
    for turn in (False, True):
        pts = [(MARK_W - px, 1 - py) if turn else (px, py) for px, py in HOOK]
        cr.move_to(x + pts[0][0] * h, y + pts[0][1] * h)
        for px, py in pts[1:]:
            cr.line_to(x + px * h, y + py * h)
        cr.close_path()


def prompt_path(cr, x, y, h):
    """Draws the ">_" between the hooks in the current colour."""
    cr.set_line_width(max(1.0, PROMPT_STROKE * h))
    cr.set_line_join(0)                       # mitre: a sharp ">"
    cr.move_to(x + 0.43 * h, y + 0.40 * h)
    cr.line_to(x + 0.64 * h, y + 0.515 * h)
    cr.line_to(x + 0.43 * h, y + 0.63 * h)
    cr.stroke()
    cr.rectangle(x + 0.60 * h, y + 0.665 * h, 0.17 * h, max(1.0, 0.065 * h))
    cr.fill()


def word_path(cr, word, x, y, cap):
    """Draws the word in the current colour, cap pixels tall."""
    for c in word:
        w, polys = GLYPHS.get(c, GLYPHS['█'])
        for poly in polys:
            cr.move_to(x + poly[0][0] * cap, y + poly[0][1] * cap)
            for px, py in poly[1:]:
                cr.line_to(x + px * cap, y + py * cap)
            cr.close_path()
        cr.fill()                             # winding fill: bars add up, the A's reversed holes cut out
        x += (w + GAP) * cap


def _rgb(hex_color):
    c = Gdk.RGBA()
    c.parse(hex_color)
    return c.red, c.green, c.blue


class BrandMark(Gtk.DrawingArea):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.frame = None            # None: still; else a dict describing this glitch frame
        self._left = 0
        self._halo_source = 0
        self.set_size_request(int(MARK_W * (DRAW_H - 2) + 7 + word_width(WORD) * round(DRAW_H * 0.5)) + 2, 18)
        self.set_tooltip_text('Chiral Terminal')
        self.connect('draw', self._draw)
        self._schedule_burst()

    # --- animation ---
    def _enabled(self):
        return self.win.cfg.get('animations', 'normal') != 'off' and self.get_mapped()

    def _schedule_burst(self):
        GLib.timeout_add(random.randint(*PAUSE_MS), self._start_burst)

    def _start_burst(self):
        if self._enabled():
            self._left = random.randint(*BURST_FRAMES)
            GLib.timeout_add(FRAME_MS, self._step)
        else:
            self._schedule_burst()
        return False

    def _step(self):
        if self._left <= 0:
            self.frame = None
            self.queue_draw()
            self._schedule_burst()
            return False
        self._left -= 1
        word = list(WORD)
        if random.random() < 0.45:
            i = random.randrange(len(word))
            word[i] = random.choice(GLITCH_CHARS)
        self.frame = {
            'split': random.choice((1, 1, 2, 3)),
            'slices': [(random.uniform(0.1, 0.85), random.uniform(0.08, 0.25), random.choice((-4, -3, -2, 2, 3, 4)))
                       for _ in range(random.choice((0, 1, 1, 2)))],
            'hide': random.random() < 0.12,          # a frame where the mark blinks out
            'word': ''.join(word),
        }
        self.queue_draw()
        return True

    # --- the halo ---
    def faithful(self):
        agents = getattr(self.win, 'agents', None)
        return bool(agents and any(getattr(s, 'bible', False) for s in agents.agents))

    def refresh_halo(self):
        """Call when agents open or close: shows or hides the halo, and runs its bobbing while shown."""
        on = self.faithful()
        if on and not self._halo_source and self.win.cfg.get('animations', 'normal') != 'off':
            self._halo_source = GLib.timeout_add(HALO_MS, self._halo_tick)
        elif not on and self._halo_source:
            GLib.source_remove(self._halo_source)
            self._halo_source = 0
        self.queue_draw()

    def _halo_tick(self):
        if not self.faithful():
            self._halo_source = 0
            self.queue_draw()
            return False
        if self.get_mapped():
            self.queue_draw()
        return True

    def _halo(self, cr, cx, top, mh, rgb=HALO):
        """A flat golden ring above the mark, with a soft glow; it bobs while animations are on."""
        phase = (time.monotonic() % HALO_PERIOD_S) / HALO_PERIOD_S * 2 * math.pi if self._halo_source else 0
        rx, ry = 0.36 * MARK_W * mh, max(2.2, 0.11 * mh)
        cy = top + ry * 0.35 + 0.8 * math.sin(phase)
        cr.save()
        cr.translate(cx, cy)
        cr.scale(rx, ry)
        cr.arc(0, 0, 1, 0, 2 * math.pi)
        cr.restore()
        path = cr.copy_path()
        for width, alpha in ((5.0, 0.10 + 0.06 * math.sin(phase)), (3.0, 0.25), (1.4, 1.0)):
            cr.new_path()
            cr.append_path(path)
            cr.set_source_rgba(rgb[0], rgb[1], rgb[2], alpha)
            cr.set_line_width(width)
            cr.stroke()

    # --- drawing ---
    def _colours(self):
        th = self.win.theme
        fg = _rgb(th['fg'])
        if th.get('crt'):
            return _rgb(self.win.accent), fg
        return CYAN, fg

    def _paint(self, cr, h, mark_rgb, word_rgb, dx, word):
        """The mark at x=dx, then the word, DRAW_H tall at most, centred."""
        top = max(0, (h - DRAW_H) // 2)
        h = min(h, DRAW_H)
        mh = h - 2
        x0, y0 = dx + 0.5, top + 1
        cr.set_source_rgb(*mark_rgb)
        mark_path(cr, x0, y0, mh)
        cr.fill()
        if self.faithful():
            self._halo(cr, x0 + MARK_W * mh / 2, max(0, top - 2), mh, HALO if mark_rgb != word_rgb else mark_rgb)
        cr.set_source_rgb(*word_rgb)
        prompt_path(cr, x0, y0, mh)
        cap = round(h * 0.5)
        word_path(cr, word, x0 + MARK_W * mh + 6, top + round((h - cap) / 2), cap)

    def _draw(self, _w, cr):
        h = self.get_allocated_height()
        w = self.get_allocated_width()
        mark_rgb, fg = self._colours()
        bg = _rgb(self.win.theme['pane'])
        f = self.frame
        if not f:
            self._paint(cr, h, mark_rgb, fg, 0, WORD)
            return False
        if f['hide']:
            return False
        # colour-split copies behind the main one
        for rgb, dx in ((SPLIT_A, -f['split']), (SPLIT_B, f['split'])):
            cr.push_group()
            self._paint(cr, h, rgb, rgb, dx, f['word'])
            cr.pop_group_to_source()
            cr.paint_with_alpha(0.75)
        self._paint(cr, h, mark_rgb, fg, 0, f['word'])
        # shifted slices
        for top, height, shift in f['slices']:
            y, sh = int(top * h), max(2, int(height * h))
            cr.save()
            cr.rectangle(0, y, w, sh)
            cr.clip()
            cr.set_source_rgb(*bg)
            cr.paint()
            self._paint(cr, h, mark_rgb, fg, shift, f['word'])
            cr.restore()
        return False
