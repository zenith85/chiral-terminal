"""CRT theme: phosphor persistence and a picture-tube look for the terminals.

Every frame the terminal is drawn offscreen and blended into a "phosphor" picture that is kept between
frames. Pixels that light up get there over ~0.15 s, so letters fade in as you type; pixels that go dark
fade a little faster, so lines that move (Enter, scrolling) leave a short ghost. Scanlines, a faint glow
and a vignette are laid on top. When nothing changes, the phosphor settles on the real picture.

The glass is curved like a TV tube: the picture bulges, its edges bow and the corners round off into
black. Nothing is cut off; text near the corners is squeezed a little. Mouse clicks go through the same
bend, so they land on the letter you see.
"""
import time

import cairo
from gi.repository import GLib

from . import gpu

try:
    import numpy as np
except ImportError:          # no numpy: a flat screen
    np = None

RISE = 0.20          # per 16 ms, share of the way a brightening pixel moves to its new value
FALL = 0.34          # ... and a darkening one (the ghost of a moved letter)
FRAME_MS = 16
SETTLE_S = 0.32      # keep animating this long after the last change
GLOW = 0.055         # strength of each of the four 1-px glow copies
SCANLINE_PERIOD = 3  # px
SCANLINE_ALPHA = 0.22
VIGNETTE_ALPHA = 0.42
REUSE_MAX = 12           # strand-only frames between full tube pictures (a missed cursor blink heals)
BEND = 7             # default curvature of the glass, in % (settings: crt_bend, 0 = flat)
SMOOTH_BAND = 2      # px: the smooth (settled) bend stretches the picture in strips this wide


def _curve(k, u):
    return 1 + k * u * u


def bend_source(x, y, w, h, k):
    """Where on the flat picture the point (x, y) of the curved glass looks (k = BEND / 100).
    Columns are stretched first (y), then rows (x); outside 0..w, 0..h is black."""
    cx, cy = w / 2, h / 2
    y2 = cy + (y - cy) * _curve(k, 2 * x / w - 1)
    x2 = cx + (x - cx) * _curve(k, 2 * y2 / h - 1)
    return x2, y2


class _Lens:
    """The bend, two ways. `fast`: a lookup table, every pixel of the glass copies one pixel of the flat
    picture (~2 ms; used while the text moves). `smooth`: cairo stretches rows, then columns, blending
    neighbouring pixels (~15 ms; used once the picture settles, so the text you read is clean)."""

    def __init__(self, surface, w, h, k):
        self.w, self.h, self.k = w, h, k
        self.mids = {}                         # the in-between picture of the smooth bend, per format
        self.index = self.keep = None
        if np is None:
            return
        pw, ph, stride = surface.get_width(), surface.get_height(), surface.get_stride() // 4
        ys, xs = np.mgrid[0:ph, 0:pw].astype(np.float32)
        sx, sy = bend_source((xs + 0.5) * w / pw, (ys + 0.5) * h / ph, w, h, k)
        px = np.floor(sx * pw / w).astype(np.int64)
        py = np.floor(sy * ph / h).astype(np.int64)
        inside = (px >= 0) & (px < pw) & (py >= 0) & (py < ph)
        self.index = np.where(inside, py * stride + px, 0).astype(np.int32)
        self.keep = inside.astype(np.uint32) * 0xFFFFFFFF     # outside the glass: black (and clear)
        self.shape, self.stride = (ph, pw), stride

    def fast(self, src, dst):
        if self.index is None:
            return self.smooth(src, dst)
        src.flush()
        dst.flush()
        flat = np.ndarray((src.get_height() * self.stride,), np.uint32, src.get_data())
        out = np.ndarray((dst.get_height(), dst.get_stride() // 4), np.uint32, dst.get_data())
        ph, pw = self.shape
        np.take(flat, self.index, out=out[:ph, :pw])
        out[:ph, :pw] &= self.keep
        dst.mark_dirty()

    def smooth(self, src, dst):
        w, h, k = self.w, self.h, self.k
        cx, cy = w / 2, h / 2
        band = SMOOTH_BAND
        fmt = dst.get_format()
        mid = self.mids.get(fmt)
        if mid is None:
            mid = self.mids[fmt] = cairo.ImageSurface(fmt, dst.get_width(), dst.get_height())
            mid.set_device_scale(*dst.get_device_scale())
        for source, target, rows in ((src, mid, True), (mid, dst, False)):
            cr = cairo.Context(target)
            cr.set_operator(cairo.OPERATOR_SOURCE)
            cr.set_source_rgba(0, 0, 0, 1 if fmt == cairo.FORMAT_RGB24 else 0)   # outside the glass
            cr.paint()
            cr.set_operator(cairo.OPERATOR_OVER)
            pos, end = 0, (h if rows else w)
            while pos < end:
                c = _curve(k, 2 * (pos + band / 2) / end - 1)
                cr.save()
                if rows:                       # row y shows flat x in cx ± (x - cx) * c
                    cr.rectangle(0, pos, w, band)
                    cr.clip()
                    cr.translate(cx, 0)
                    cr.scale(1 / c, 1)
                    cr.translate(-cx, 0)
                else:                          # column x shows y in cy ± (y - cy) * c
                    cr.rectangle(pos, 0, band, h)
                    cr.clip()
                    cr.translate(0, cy)
                    cr.scale(1, 1 / c)
                    cr.translate(0, -cy)
                pat = cairo.SurfacePattern(source)
                pat.set_filter(cairo.FILTER_BILINEAR)
                cr.set_source(pat)
                cr.paint()
                cr.restore()
                pos += band


def _surface(w, h, scale, fmt=cairo.FORMAT_RGB24):
    s = cairo.ImageSurface(fmt, max(1, int(w * scale)), max(1, int(h * scale)))
    s.set_device_scale(scale, scale)
    return s


def _overlay(w, h, scale):
    """Scanlines and vignette, drawn once per size."""
    s = _surface(w, h, scale, cairo.FORMAT_ARGB32)
    cr = cairo.Context(s)
    cr.set_source_rgba(0, 0, 0, SCANLINE_ALPHA)
    y = SCANLINE_PERIOD - 1
    while y < h:
        cr.rectangle(0, y, w, 1)
        y += SCANLINE_PERIOD
    cr.fill()
    r = (w * w + h * h) ** 0.5 / 2
    g = cairo.RadialGradient(w / 2, h / 2, r * 0.45, w / 2, h / 2, r * 1.05)
    g.add_color_stop_rgba(0, 0, 0, 0, 0)
    g.add_color_stop_rgba(1, 0, 0, 0, VIGNETTE_ALPHA)
    cr.set_source(g)
    cr.paint()
    return s


class Phosphor:
    """The CRT picture of one terminal. `animate()` says whether persistence runs (CRT theme, animations on)."""

    def __init__(self, term, animate, bend=lambda: BEND, over=None, look=None, use_gpu=lambda: True):
        self.term = term
        self.animate = animate
        self.bend = bend             # curvature of the glass, in %
        self.k = 0.0                 # ... as used for the picture on screen (mouse clicks follow it)
        self.over = over             # over(cr, w, h): drawn on top of the tube picture (the strands, CPU)
        self.look = look             # look() -> {'bg', 'fg', 't', 'strength', 'strands'}: for the GPU
        self.use_gpu = use_gpu
        self.tube = None             # this terminal's textures on the GPU
        self.gpu_frame = self.gpu_out = None
        term.connect('destroy', lambda *_: self._free_gpu())
        self.picture = None          # the last full tube picture, reused while only the strands move
        self.strands_only = False    # set just before a redraw that only moves the strands
        self.reused = 0
        self.inner = False           # True while the real terminal draws into our offscreen frame
        self.size = None
        self.frame = self.screen = self.tmp = self.overlay = None
        self.lens = self.bent = self.flat_overlay = None
        self.until = 0.0
        self.last = 0.0
        self.tick = 0
        term.connect('contents-changed', lambda *_: self.kick())
        term.connect('cursor-moved', lambda *_: self.kick())
        adj = term.get_vadjustment()
        if adj is not None:
            adj.connect('value-changed', lambda *_: self.kick())

    def kick(self):
        """The text changed: animate for a moment."""
        if not self.animate():
            return
        self.until = time.monotonic() + SETTLE_S
        if not self.tick:
            self.tick = GLib.timeout_add(FRAME_MS, self._tick)

    def _tick(self):
        self.term.queue_draw()
        if time.monotonic() > self.until:
            self.tick = 0
            return False
        return True

    def draw(self, cr):
        t = self.term
        w, h, scale = t.get_allocated_width(), t.get_allocated_height(), t.get_scale_factor()
        if w < 2 or h < 2:
            return False
        fresh = self.size != (w, h, scale)
        quick, self.strands_only = self.strands_only, False
        now = time.monotonic()
        k = max(0.0, min(30.0, float(self.bend() or 0))) / 100
        if self.look is not None and self.use_gpu():
            ctx = gpu.get()
            if ctx is not None:
                try:
                    return self._draw_gpu(cr, ctx, w, h, scale, k, quick, now)
                except Exception as e:  # noqa: BLE001 - driver trouble: the CPU takes over for good
                    gpu.disable(str(e))
                    self.tube = None
                    fresh = True
        elif self.tube is not None:
            self._free_gpu()
            fresh = True                       # back on the CPU: start its pictures afresh
        self.k = k
        if (quick and not fresh and self.picture is not None and now > self.until + 0.05
                and self.reused < REUSE_MAX):
            self.reused += 1                   # only the strands moved: the tube picture is as it was
            self._show(cr, w, h)
            return True
        self.reused = 0
        if fresh:
            self.size = (w, h, scale)
            self.frame, self.screen, self.tmp, self.picture = (_surface(w, h, scale) for _ in range(4))
            self.overlay = _overlay(w, h, scale)
            self.flat_overlay = self.overlay
            self.lens = self.bent = None
        if (self.lens.k if self.lens else 0) != k:
            self.lens = _Lens(self.screen, w, h, k) if k else None
            self.bent = _surface(w, h, scale) if k else None
            self.overlay = self.flat_overlay
            if self.lens is not None:          # the scanlines bend with the glass
                self.overlay = _surface(w, h, scale, cairo.FORMAT_ARGB32)
                self.lens.smooth(self.flat_overlay, self.overlay)

        self.inner = True                      # the terminal paints its background and text here
        try:
            t.draw(cairo.Context(self.frame))
        finally:
            self.inner = False

        moving = not fresh and now <= self.until + 0.05 and self.animate()
        if moving:
            self._blend(min(max(now - self.last, 0.001), 0.1))
        else:                                  # settled: the phosphor shows the real picture
            sc = cairo.Context(self.screen)
            sc.set_operator(cairo.OPERATOR_SOURCE)
            sc.set_source_surface(self.frame, 0, 0)
            sc.paint()
        self.last = now

        shown = self.screen
        if self.lens is not None:              # through the curved glass: fast while moving, smooth at rest
            (self.lens.fast if moving else self.lens.smooth)(self.screen, self.bent)
            shown = self.bent
        pc = cairo.Context(self.picture)       # the tube picture, kept for frames where only the strands move
        self._compose(pc, shown)
        self._show(cr, w, h)
        return True

    def _draw_gpu(self, cr, ctx, w, h, scale, k, quick, now):
        """The GPU path: the terminal draws its text only when it changed; the GPU does the rest."""
        t = self.term
        pw, ph = max(1, int(w * scale)), max(1, int(h * scale))
        ctx.current()
        new = self.tube is None or (self.tube.pw, self.tube.ph) != (pw, ph)
        if new:
            self._free_gpu()
            self.tube = gpu.Tube(ctx, pw, ph)
            self.gpu_frame, self.gpu_out = _surface(w, h, scale), _surface(w, h, scale)
        moving = not new and now <= self.until + 0.05 and self.animate()
        if new or not quick or moving:
            self.inner = True                  # the terminal paints its background and text here
            try:
                t.draw(cairo.Context(self.gpu_frame))
            finally:
                self.inner = False
            self.tube.upload(self.gpu_frame)
            if moving:
                steps = min(max(now - self.last, 0.001), 0.1) / 0.016
                self.tube.phosphor(1 - (1 - RISE) ** steps, 1 - (1 - FALL) ** steps)
            else:                              # settled: the phosphor shows the real picture
                self.tube.phosphor(1.0, 1.0)
        self.last = now
        self.k = k
        look = self.look()
        self.tube.render(self.gpu_out, {
            'size': (w, h), 'k': k, 'glow': GLOW, 'scan_alpha': SCANLINE_ALPHA, 'scan_period': SCANLINE_PERIOD,
            'vig_alpha': VIGNETTE_ALPHA, 'scale': scale, 'bg': look['bg'], 'fg': look['fg'], 't': look['t'],
            'strength': look['strength'], 'alpha': look['alpha'], 'knot_alpha': look['knot_alpha'],
            'strands': look['strands']})
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_surface(self.gpu_out, 0, 0)
        cr.paint()
        cr.restore()
        return True

    def on_gpu(self):
        return self.tube is not None

    def _free_gpu(self):
        if self.tube is not None:
            try:
                self.tube.free()
            except Exception:  # noqa: BLE001
                pass
        self.tube = None
        self.gpu_frame = self.gpu_out = None

    def _show(self, cr, w, h):
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_surface(self.picture, 0, 0)
        cr.paint()
        cr.restore()
        if self.over is not None:
            cr.save()
            self.over(cr, w, h)
            cr.restore()

    def _compose(self, cr, shown):
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_surface(shown, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_ADD)    # glow: the picture again, 1 px around, faintly
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            cr.set_source_surface(shown, dx, dy)
            cr.paint_with_alpha(GLOW)
        cr.set_operator(cairo.OPERATOR_OVER)
        cr.set_source_surface(self.overlay, 0, 0)
        cr.paint()
        cr.restore()

    def _blend(self, dt):
        """screen = per pixel: brightening → slow step (RISE), darkening → fast step (FALL).
        Both steps are made; with RISE < FALL the darker of the two is the right one in either case."""
        steps = dt / 0.016
        k_rise = 1 - (1 - RISE) ** steps
        k_fall = 1 - (1 - FALL) ** steps
        tc = cairo.Context(self.tmp)
        tc.set_operator(cairo.OPERATOR_SOURCE)
        tc.set_source_surface(self.screen, 0, 0)
        tc.paint()
        tc.set_operator(cairo.OPERATOR_OVER)
        tc.set_source_surface(self.frame, 0, 0)
        tc.paint_with_alpha(k_fall)
        sc = cairo.Context(self.screen)
        sc.set_source_surface(self.frame, 0, 0)
        sc.paint_with_alpha(k_rise)
        sc.set_operator(cairo.OPERATOR_DARKEN)
        sc.set_source_surface(self.tmp, 0, 0)
        sc.paint()
