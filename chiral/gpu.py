"""The CRT picture on the graphics card (OpenGL through EGL, no extra Python packages).

The terminal still draws its text on the CPU, only when it changes; that picture goes to the GPU once.
Everything else runs there as shaders, every frame: the phosphor fade, the curved glass, the glow,
scanlines and vignette, and the strands behind the text (with their full sway). The finished picture
comes back to be shown in the GTK window.

One OpenGL context serves every terminal. If anything is missing (no EGL, no OpenGL 3.3), `get()`
returns None and the CRT theme is drawn on the CPU as before.
"""
import ctypes
import ctypes.util
import os
import sys

MAX_STRANDS = 32
VEC4_PER_STRAND = 5

# ---- EGL / GL constants ----
EGL_OPENGL_API = 0x30A2
EGL_SURFACE_TYPE, EGL_PBUFFER_BIT = 0x3033, 0x0001
EGL_RENDERABLE_TYPE, EGL_OPENGL_BIT = 0x3040, 0x0008
EGL_RED_SIZE, EGL_GREEN_SIZE, EGL_BLUE_SIZE = 0x3024, 0x3023, 0x3022
EGL_WIDTH, EGL_HEIGHT = 0x3057, 0x3056
EGL_NONE = 0x3038
EGL_CONTEXT_MAJOR_VERSION, EGL_CONTEXT_MINOR_VERSION = 0x3098, 0x30FB
EGL_CONTEXT_OPENGL_PROFILE_MASK, EGL_CONTEXT_OPENGL_CORE_PROFILE_BIT = 0x30FD, 0x1
EGL_PLATFORM_DEVICE_EXT = 0x313F

GL_TEXTURE_2D = 0x0DE1
GL_RGBA8 = 0x8058
GL_BGRA = 0x80E1
GL_UNSIGNED_BYTE = 0x1401
GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER = 0x2801, 0x2800
GL_LINEAR = 0x2601
GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE = 0x2802, 0x2803, 0x812F
GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_FRAMEBUFFER_COMPLETE = 0x8D40, 0x8CE0, 0x8CD5
GL_VERTEX_SHADER, GL_FRAGMENT_SHADER = 0x8B31, 0x8B30
GL_COMPILE_STATUS, GL_LINK_STATUS = 0x8B81, 0x8B82
GL_TRIANGLES = 0x0004
GL_TEXTURE0 = 0x84C0
GL_UNPACK_ROW_LENGTH, GL_UNPACK_ALIGNMENT = 0x0CF2, 0x0CF5
GL_PACK_ROW_LENGTH, GL_PACK_ALIGNMENT = 0x0D02, 0x0D05

VERTEX = b'''#version 330 core
void main() {                       // one triangle that covers the whole target
    vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
'''

# phosphor: brightening pixels move a short step towards the new picture, darkening ones a longer one
BLEND = b'''#version 330 core
uniform sampler2D u_old, u_new;
uniform float u_rise, u_fall;
out vec4 o;
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec3 a = texelFetch(u_old, p, 0).rgb, b = texelFetch(u_new, p, 0).rgb;
    o = vec4(min(a + (b - a) * u_rise, a + (b - a) * u_fall), 1.0);
}
'''

# the tube: glass bend, strands behind the text, glow, scanlines, vignette. Rows run top to bottom in
# memory and here alike (gl_FragCoord.y = row), so nothing is flipped on the way in or out.
TUBE = b'''#version 330 core
#define PI 3.14159265
uniform sampler2D u_screen;
uniform vec2 u_px;            // picture size in pixels
uniform vec2 u_size;          // ... in GTK units (differs on HiDPI)
uniform float u_k, u_glow, u_scan_alpha, u_scan_period, u_vig_alpha, u_scale;
uniform vec3 u_bg, u_fg;
uniform float u_t, u_strength, u_alpha, u_knot_alpha;
uniform int u_n;
uniform vec4 u_s[%d];
out vec4 o;

vec2 bend(vec2 n) {           // a point of the curved glass -> the flat picture (0..1)
    float y2 = 0.5 + (n.y - 0.5) * (1.0 + u_k * (2.0 * n.x - 1.0) * (2.0 * n.x - 1.0));
    float x2 = 0.5 + (n.x - 0.5) * (1.0 + u_k * (2.0 * y2 - 1.0) * (2.0 * y2 - 1.0));
    return vec2(x2, y2);
}
bool outside(vec2 s) { return s.x < 0.0 || s.y < 0.0 || s.x > 1.0 || s.y > 1.0; }
vec3 pick(vec2 frag) {
    vec2 s = bend(frag / u_px);
    return outside(s) ? vec3(0.0) : texture(u_screen, s).rgb;
}
float sx(int i, float y) {    // strand i: its x (GTK units) at height y (0..1)
    vec4 a = u_s[i * 5], b = u_s[i * 5 + 1];
    return (a.x + a.y * sin(a.z * y * PI + a.w * u_t + b.x)
                + b.y * sin(b.z * y * PI - b.w * u_t + b.x * 1.7)) * u_size.x;
}
float thick(int i, float y) {
    vec4 c = u_s[i * 5 + 2];
    float wave = 0.5 + 0.5 * sin(c.y * PI * y + c.z * u_t + c.w);
    float ripple = 0.5 + 0.5 * sin(3.1 * c.y * PI * y - 0.5 * c.z * u_t);
    return max(0.15, c.x * (0.15 + 1.25 * wave * (0.7 + 0.3 * ripple)));
}
float strands(vec2 q) {       // q: a point of the flat picture, in GTK units
    float y = q.y / u_size.y, cover = 0.0;
    for (int i = 0; i < u_n; i++) {
        float p = u_s[i * 5 + 3].x;
        if (p <= 0.0) continue;
        float th = thick(i, y);
        float d = abs(q.x - sx(i, y));
        float a = clamp(th * 0.5 + 0.5 - d, 0.0, 1.0) * min(th, 1.0)
                  * p * u_alpha * (0.55 + 0.45 * min(1.0, th / 1.5));
        vec4 e = u_s[i * 5 + 4];
        for (int j = 0; j < 2; j++) {
            float ky = mod((j == 0 ? e.x : e.z) + (j == 0 ? e.y : e.w) * u_t, 1.0);
            float r = 1.2 + thick(i, ky);
            float dist = length(q - vec2(sx(i, ky), ky * u_size.y));
            a = max(a, clamp(r + 0.5 - dist, 0.0, 1.0) * p * u_knot_alpha * sin(ky * PI));
        }
        cover += min(1.0, a * u_strength) * (1.0 - cover);
    }
    return cover;
}
void main() {
    vec2 f = gl_FragCoord.xy;
    vec2 s = bend(f / u_px);
    if (outside(s)) { o = vec4(0.0, 0.0, 0.0, 1.0); return; }
    vec3 c = texture(u_screen, s).rgb;
    vec2 q = s * u_size;
    if (u_n > 0) {            // behind the text: only where the picture shows the background
        vec3 diff = abs(c - u_bg);
        float text = smoothstep(0.05, 0.25, max(diff.r, max(diff.g, diff.b)));
        c = mix(c, u_fg, strands(q) * (1.0 - text));
    }
    float g = u_scale;
    c += u_glow * (pick(f + vec2(-g, 0.0)) + pick(f + vec2(g, 0.0)) + pick(f + vec2(0.0, -g)) + pick(f + vec2(0.0, g)));
    if (mod(floor(q.y), u_scan_period) == u_scan_period - 1.0) c *= 1.0 - u_scan_alpha;
    float r = length(u_size) * 0.5;
    float v = clamp((length(q - u_size * 0.5) - 0.45 * r) / (0.6 * r), 0.0, 1.0);
    c *= 1.0 - u_vig_alpha * v;
    o = vec4(min(c, vec3(1.0)), 1.0);
}
''' % (MAX_STRANDS * VEC4_PER_STRAND)


class _GL:
    """The OpenGL functions, looked up through eglGetProcAddress."""

    SIGS = {
        'glGetError': (ctypes.c_uint, []),
        'glGenTextures': (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
        'glDeleteTextures': (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
        'glBindTexture': (None, [ctypes.c_uint, ctypes.c_uint]),
        'glTexImage2D': (None, [ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]),
        'glTexSubImage2D': (None, [ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]),
        'glTexParameteri': (None, [ctypes.c_uint, ctypes.c_uint, ctypes.c_int]),
        'glPixelStorei': (None, [ctypes.c_uint, ctypes.c_int]),
        'glGenFramebuffers': (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
        'glDeleteFramebuffers': (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
        'glBindFramebuffer': (None, [ctypes.c_uint, ctypes.c_uint]),
        'glFramebufferTexture2D': (None, [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_int]),
        'glCheckFramebufferStatus': (ctypes.c_uint, [ctypes.c_uint]),
        'glCreateShader': (ctypes.c_uint, [ctypes.c_uint]),
        'glShaderSource': (None, [ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_char_p), ctypes.c_void_p]),
        'glCompileShader': (None, [ctypes.c_uint]),
        'glGetShaderiv': (None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]),
        'glGetShaderInfoLog': (None, [ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.c_char_p]),
        'glCreateProgram': (ctypes.c_uint, []),
        'glAttachShader': (None, [ctypes.c_uint, ctypes.c_uint]),
        'glLinkProgram': (None, [ctypes.c_uint]),
        'glGetProgramiv': (None, [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)]),
        'glGetProgramInfoLog': (None, [ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.c_char_p]),
        'glUseProgram': (None, [ctypes.c_uint]),
        'glGetUniformLocation': (ctypes.c_int, [ctypes.c_uint, ctypes.c_char_p]),
        'glUniform1i': (None, [ctypes.c_int, ctypes.c_int]),
        'glUniform1f': (None, [ctypes.c_int, ctypes.c_float]),
        'glUniform2f': (None, [ctypes.c_int, ctypes.c_float, ctypes.c_float]),
        'glUniform3f': (None, [ctypes.c_int, ctypes.c_float, ctypes.c_float, ctypes.c_float]),
        'glUniform4fv': (None, [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_float)]),
        'glActiveTexture': (None, [ctypes.c_uint]),
        'glViewport': (None, [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]),
        'glGenVertexArrays': (None, [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]),
        'glBindVertexArray': (None, [ctypes.c_uint]),
        'glDrawArrays': (None, [ctypes.c_uint, ctypes.c_int, ctypes.c_int]),
        'glReadPixels': (None, [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
                                ctypes.c_uint, ctypes.c_void_p]),
    }

    def __init__(self, get_proc):
        for name, (res, args) in self.SIGS.items():
            addr = get_proc(name.encode())
            if not addr:
                raise RuntimeError('OpenGL function missing: ' + name)
            setattr(self, name[2:], ctypes.CFUNCTYPE(res, *args)(addr))


class Context:
    """The process's one OpenGL context (EGL, no window), current on the GTK thread."""

    def __init__(self):
        name = ctypes.util.find_library('EGL') or 'libEGL.so.1'
        egl = self.egl = ctypes.CDLL(name)
        vp, i32 = ctypes.c_void_p, ctypes.c_int32
        egl.eglGetProcAddress.restype, egl.eglGetProcAddress.argtypes = vp, [ctypes.c_char_p]
        egl.eglGetDisplay.restype, egl.eglGetDisplay.argtypes = vp, [vp]
        egl.eglInitialize.restype, egl.eglInitialize.argtypes = ctypes.c_uint, [vp, vp, vp]
        egl.eglBindAPI.restype, egl.eglBindAPI.argtypes = ctypes.c_uint, [ctypes.c_uint]
        egl.eglChooseConfig.restype = ctypes.c_uint
        egl.eglChooseConfig.argtypes = [vp, ctypes.POINTER(i32), ctypes.POINTER(vp), i32, ctypes.POINTER(i32)]
        egl.eglCreateContext.restype, egl.eglCreateContext.argtypes = vp, [vp, vp, vp, ctypes.POINTER(i32)]
        egl.eglCreatePbufferSurface.restype = vp
        egl.eglCreatePbufferSurface.argtypes = [vp, vp, ctypes.POINTER(i32)]
        egl.eglMakeCurrent.restype, egl.eglMakeCurrent.argtypes = ctypes.c_uint, [vp, vp, vp, vp]

        def attribs(*vals):
            return (i32 * (len(vals) + 1))(*vals, EGL_NONE)

        dpy = self._display()
        if not dpy or not egl.eglInitialize(dpy, None, None):
            raise RuntimeError('no EGL display')
        if not egl.eglBindAPI(EGL_OPENGL_API):
            raise RuntimeError('EGL has no desktop OpenGL')
        config, count = vp(), i32()
        want = attribs(EGL_SURFACE_TYPE, EGL_PBUFFER_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_BIT,
                       EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8)
        if not egl.eglChooseConfig(dpy, want, ctypes.byref(config), 1, ctypes.byref(count)) or count.value < 1:
            raise RuntimeError('no EGL config for OpenGL')
        ctx = egl.eglCreateContext(dpy, config, None, attribs(
            EGL_CONTEXT_MAJOR_VERSION, 3, EGL_CONTEXT_MINOR_VERSION, 3,
            EGL_CONTEXT_OPENGL_PROFILE_MASK, EGL_CONTEXT_OPENGL_CORE_PROFILE_BIT))
        if not ctx:
            raise RuntimeError('no OpenGL 3.3 context')
        surf = egl.eglCreatePbufferSurface(dpy, config, attribs(EGL_WIDTH, 1, EGL_HEIGHT, 1))
        if not egl.eglMakeCurrent(dpy, surf, surf, ctx):
            raise RuntimeError('cannot use the OpenGL context')
        self.dpy, self.surf, self.ctx = dpy, surf, ctx

        self.gl = gl = _GL(egl.eglGetProcAddress)
        vao = ctypes.c_uint()
        gl.GenVertexArrays(1, ctypes.byref(vao))
        gl.BindVertexArray(vao.value)
        self.blend = self._program(BLEND)
        self.tube = self._program(TUBE)
        self.loc = {}
        for prog, names in ((self.blend, ('u_old', 'u_new', 'u_rise', 'u_fall')),
                            (self.tube, ('u_screen', 'u_px', 'u_size', 'u_k', 'u_glow', 'u_scan_alpha',
                                         'u_scan_period', 'u_vig_alpha', 'u_scale', 'u_bg', 'u_fg', 'u_t',
                                         'u_strength', 'u_alpha', 'u_knot_alpha', 'u_n', 'u_s'))):
            for n in names:
                self.loc[(prog, n)] = gl.GetUniformLocation(prog, n.encode())
        if gl.GetError():
            raise RuntimeError('OpenGL error while starting')

    def _display(self):
        egl = self.egl
        dpy = egl.eglGetDisplay(None)                 # EGL_DEFAULT_DISPLAY
        if dpy:
            return dpy
        try:                                          # no default display: the first GPU, headless
            vp, i32 = ctypes.c_void_p, ctypes.c_int32
            query = ctypes.CFUNCTYPE(ctypes.c_uint, i32, ctypes.POINTER(vp), ctypes.POINTER(i32))(
                egl.eglGetProcAddress(b'eglQueryDevicesEXT'))
            platform = ctypes.CFUNCTYPE(vp, ctypes.c_uint, vp, vp)(egl.eglGetProcAddress(b'eglGetPlatformDisplayEXT'))
            devs, n = (vp * 4)(), i32()
            if query(4, devs, ctypes.byref(n)) and n.value:
                return platform(EGL_PLATFORM_DEVICE_EXT, devs[0], None)
        except (TypeError, ValueError, OSError):
            pass
        return None

    def current(self):
        self.egl.eglMakeCurrent(self.dpy, self.surf, self.surf, self.ctx)

    def _program(self, frag_src):
        gl = self.gl
        prog = gl.CreateProgram()
        for kind, src in ((GL_VERTEX_SHADER, VERTEX), (GL_FRAGMENT_SHADER, frag_src)):
            sh = gl.CreateShader(kind)
            arr = (ctypes.c_char_p * 1)(src)
            gl.ShaderSource(sh, 1, arr, None)
            gl.CompileShader(sh)
            ok = ctypes.c_int()
            gl.GetShaderiv(sh, GL_COMPILE_STATUS, ctypes.byref(ok))
            if not ok.value:
                log = ctypes.create_string_buffer(4096)
                gl.GetShaderInfoLog(sh, 4096, None, log)
                raise RuntimeError('shader: ' + log.value.decode(errors='replace'))
            gl.AttachShader(prog, sh)
        gl.LinkProgram(prog)
        ok = ctypes.c_int()
        gl.GetProgramiv(prog, GL_LINK_STATUS, ctypes.byref(ok))
        if not ok.value:
            log = ctypes.create_string_buffer(4096)
            gl.GetProgramInfoLog(prog, 4096, None, log)
            raise RuntimeError('shader link: ' + log.value.decode(errors='replace'))
        return prog


_ctx = None
_failed = False


def get():
    """The shared GPU context, or None (then the CPU draws the CRT)."""
    global _ctx, _failed
    if _ctx is None and not _failed:
        # NVIDIA: wait for the GPU by sleeping, not spinning (2.7 -> 0.7 ms of CPU a frame). Read when
        # the driver starts, then taken out so the programs in the terminals do not inherit it.
        added = '__GL_YIELD' not in os.environ
        if added:
            os.environ['__GL_YIELD'] = 'USLEEP'
        try:
            _ctx = Context()
        except Exception as e:  # noqa: BLE001 - any driver trouble: stay on the CPU
            _failed = True
            print('chiral: CRT on the CPU (GPU not available: %s)' % e, file=sys.stderr)
        finally:
            if added:
                os.environ.pop('__GL_YIELD', None)
    return _ctx


def disable(reason):
    global _ctx, _failed
    _ctx, _failed = None, True
    print('chiral: CRT back on the CPU (%s)' % reason, file=sys.stderr)


def _buffer(surface):
    return (ctypes.c_char * (surface.get_stride() * surface.get_height())).from_buffer(surface.get_data())


class Tube:
    """One terminal's textures on the GPU: the text picture, the phosphor (two, in turn) and the result."""

    def __init__(self, ctx, pw, ph):
        self.ctx, self.pw, self.ph = ctx, pw, ph
        gl = ctx.gl
        ids = (ctypes.c_uint * 4)()
        gl.GenTextures(4, ids)
        self.tex = list(ids)                       # 0: text picture, 1/2: phosphor, 3: result
        fbs = (ctypes.c_uint * 3)()
        gl.GenFramebuffers(3, fbs)
        self.fbo = list(fbs)                       # for textures 1, 2, 3
        for t in self.tex:
            gl.BindTexture(GL_TEXTURE_2D, t)
            gl.TexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, pw, ph, 0, GL_BGRA, GL_UNSIGNED_BYTE, None)
            gl.TexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            gl.TexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            gl.TexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
            gl.TexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
        for fb, t in zip(self.fbo, self.tex[1:]):
            gl.BindFramebuffer(GL_FRAMEBUFFER, fb)
            gl.FramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, t, 0)
            if gl.CheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE:
                raise RuntimeError('framebuffer incomplete')
        self.cur = 1                               # which phosphor texture holds the picture

    def free(self):
        gl = self.ctx.gl
        self.ctx.current()
        gl.DeleteTextures(4, (ctypes.c_uint * 4)(*self.tex))
        gl.DeleteFramebuffers(3, (ctypes.c_uint * 3)(*self.fbo))

    def upload(self, surface):
        """The terminal's fresh text picture (cairo RGB24 = BGRA bytes)."""
        gl = self.ctx.gl
        surface.flush()
        gl.BindTexture(GL_TEXTURE_2D, self.tex[0])
        gl.PixelStorei(GL_UNPACK_ROW_LENGTH, surface.get_stride() // 4)
        gl.PixelStorei(GL_UNPACK_ALIGNMENT, 4)
        gl.TexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, self.pw, self.ph, GL_BGRA, GL_UNSIGNED_BYTE,
                         ctypes.addressof(_buffer(surface)))
        gl.PixelStorei(GL_UNPACK_ROW_LENGTH, 0)

    def phosphor(self, rise, fall):
        """phosphor = blend(phosphor, text picture); rise = fall = 1 settles on the text picture."""
        ctx, gl = self.ctx, self.ctx.gl
        old, new = self.cur, 3 - self.cur
        gl.BindFramebuffer(GL_FRAMEBUFFER, self.fbo[new - 1])
        gl.Viewport(0, 0, self.pw, self.ph)
        gl.UseProgram(ctx.blend)
        gl.ActiveTexture(GL_TEXTURE0)
        gl.BindTexture(GL_TEXTURE_2D, self.tex[old])
        gl.ActiveTexture(GL_TEXTURE0 + 1)
        gl.BindTexture(GL_TEXTURE_2D, self.tex[0])
        gl.Uniform1i(ctx.loc[(ctx.blend, 'u_old')], 0)
        gl.Uniform1i(ctx.loc[(ctx.blend, 'u_new')], 1)
        gl.Uniform1f(ctx.loc[(ctx.blend, 'u_rise')], rise)
        gl.Uniform1f(ctx.loc[(ctx.blend, 'u_fall')], fall)
        gl.DrawArrays(GL_TRIANGLES, 0, 3)
        gl.ActiveTexture(GL_TEXTURE0)
        self.cur = new

    def render(self, out, p):
        """The tube picture into cairo surface `out` (RGB24, pw x ph). p: the look (see Phosphor)."""
        ctx, gl = self.ctx, self.ctx.gl
        loc = lambda n: ctx.loc[(ctx.tube, n)]   # noqa: E731
        gl.BindFramebuffer(GL_FRAMEBUFFER, self.fbo[2])
        gl.Viewport(0, 0, self.pw, self.ph)
        gl.UseProgram(ctx.tube)
        gl.ActiveTexture(GL_TEXTURE0)
        gl.BindTexture(GL_TEXTURE_2D, self.tex[self.cur])
        gl.Uniform1i(loc('u_screen'), 0)
        gl.Uniform2f(loc('u_px'), self.pw, self.ph)
        gl.Uniform2f(loc('u_size'), *p['size'])
        gl.Uniform1f(loc('u_k'), p['k'])
        gl.Uniform1f(loc('u_glow'), p['glow'])
        gl.Uniform1f(loc('u_scan_alpha'), p['scan_alpha'])
        gl.Uniform1f(loc('u_scan_period'), p['scan_period'])
        gl.Uniform1f(loc('u_vig_alpha'), p['vig_alpha'])
        gl.Uniform1f(loc('u_scale'), p['scale'])
        gl.Uniform3f(loc('u_bg'), *p['bg'])
        gl.Uniform3f(loc('u_fg'), *p['fg'])
        gl.Uniform1f(loc('u_t'), p['t'])
        gl.Uniform1f(loc('u_strength'), p['strength'])
        gl.Uniform1f(loc('u_alpha'), p['alpha'])
        gl.Uniform1f(loc('u_knot_alpha'), p['knot_alpha'])
        strands = p['strands'][:MAX_STRANDS * VEC4_PER_STRAND * 4]
        n = len(strands) // (VEC4_PER_STRAND * 4)
        gl.Uniform1i(loc('u_n'), n)
        if n:
            gl.Uniform4fv(loc('u_s'), n * VEC4_PER_STRAND, (ctypes.c_float * len(strands))(*strands))
        gl.DrawArrays(GL_TRIANGLES, 0, 3)
        out.flush()
        gl.PixelStorei(GL_PACK_ROW_LENGTH, out.get_stride() // 4)
        gl.PixelStorei(GL_PACK_ALIGNMENT, 4)
        gl.ReadPixels(0, 0, self.pw, self.ph, GL_BGRA, GL_UNSIGNED_BYTE, ctypes.addressof(_buffer(out)))
        gl.PixelStorei(GL_PACK_ROW_LENGTH, 0)
        out.mark_dirty()
        err = gl.GetError()
        if err:
            raise RuntimeError('OpenGL error 0x%x' % err)
