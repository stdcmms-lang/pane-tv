# Rendering test for the TV: a "window box" behind the screen, drawn with an
# off-axis projection from a simulated head that circles slowly, so the
# parallax is visible. Prints the GL renderer and the frame rate.
# Runs on the TV's Python 2.7 through ctypes: SDL2 (LG's webOS/Wayland build) + GLES2.
# Usage (on the TV): python2.7 gltest.py [seconds] [extra cubes] [full-screen lit layers]
# The last two add load to find the GPU's budget; "work" is CPU+GPU time per frame (glFinish).

from __future__ import division, print_function

import array
import ctypes
import math
import os
import sys
import time

os.environ.setdefault("XDG_RUNTIME_DIR", "/tmp/xdg")
os.environ.setdefault("WAYLAND_DISPLAY", "wayland-0")
os.environ.setdefault("SDL_VIDEODRIVER", "wayland")

SCREEN_W, SCREEN_H = 1.43, 0.80  # metres: 65" 16:9 panel, visible area
BOX_DEPTH = 1.2

sdl = ctypes.CDLL("libSDL2-2.0.so.0")
gl = ctypes.CDLL("libGLESv2.so.2")

sdl.SDL_CreateWindow.restype = ctypes.c_void_p
sdl.SDL_CreateWindow.argtypes = [ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint32]
sdl.SDL_GL_CreateContext.restype = ctypes.c_void_p
sdl.SDL_GL_CreateContext.argtypes = [ctypes.c_void_p]
sdl.SDL_GL_SwapWindow.argtypes = [ctypes.c_void_p]
sdl.SDL_GL_GetDrawableSize.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
sdl.SDL_GetError.restype = ctypes.c_char_p
sdl.SDL_DestroyWindow.argtypes = [ctypes.c_void_p]
sdl.SDL_GL_DeleteContext.argtypes = [ctypes.c_void_p]
sdl.SDL_SetHint.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
gl.glGetString.restype = ctypes.c_char_p
gl.glCreateShader.restype = ctypes.c_uint
gl.glCreateProgram.restype = ctypes.c_uint
gl.glGetUniformLocation.restype = ctypes.c_int
gl.glGetUniformLocation.argtypes = [ctypes.c_uint, ctypes.c_char_p]
gl.glUniformMatrix4fv.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_ubyte, ctypes.c_void_p]
gl.glVertexAttribPointer.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint, ctypes.c_ubyte, ctypes.c_int, ctypes.c_void_p]
gl.glBufferData.argtypes = [ctypes.c_uint, ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint]
gl.glClearColor.argtypes = [ctypes.c_float] * 4

SDL_INIT_VIDEO = 0x20
SDL_WINDOW_FULLSCREEN = 0x1
SDL_WINDOW_OPENGL = 0x2
SDL_GL_DEPTH_SIZE, SDL_GL_CONTEXT_MAJOR_VERSION, SDL_GL_CONTEXT_MINOR_VERSION, SDL_GL_CONTEXT_PROFILE_MASK = 6, 17, 18, 21
SDL_GL_CONTEXT_PROFILE_ES = 4
SDL_QUIT, SDL_KEYDOWN = 0x100, 0x300
GL_VERTEX_SHADER, GL_FRAGMENT_SHADER = 0x8B31, 0x8B30
GL_COMPILE_STATUS, GL_LINK_STATUS = 0x8B81, 0x8B82
GL_ARRAY_BUFFER, GL_STATIC_DRAW, GL_FLOAT = 0x8892, 0x88E4, 0x1406
GL_COLOR_BUFFER_BIT, GL_DEPTH_BUFFER_BIT, GL_DEPTH_TEST = 0x4000, 0x100, 0x0B71
GL_LINES, GL_TRIANGLES = 0x0001, 0x0004
GL_VENDOR, GL_RENDERER, GL_VERSION = 0x1F00, 0x1F01, 0x1F02

VERTEX = b"""
attribute vec3 position;
attribute vec3 color;
uniform mat4 mvp;
varying vec3 v_color;
void main() { v_color = color; gl_Position = mvp * vec4(position, 1.0); }
"""
FRAGMENT = b"""
precision mediump float;
varying vec3 v_color;
void main() { gl_FragColor = vec4(v_color, 1.0); }
"""
# A moderately expensive per-pixel shader (a few lights), drawn as full-screen layers to measure fill rate.
LIT_FRAGMENT = b"""
precision mediump float;
varying vec3 v_color;
void main() {
  vec2 p = gl_FragCoord.xy / vec2(1920.0, 1080.0);
  vec3 c = vec3(0.0);
  for (int i = 0; i < 4; i++) {
    vec2 l = vec2(0.2 + 0.2 * float(i), 0.5);
    c += v_color * 0.02 / (0.01 + dot(p - l, p - l));
  }
  gl_FragColor = vec4(c * 0.25, 0.25);
}
"""


def compile_program(fragment=FRAGMENT):
    program = gl.glCreateProgram()
    for kind, source in ((GL_VERTEX_SHADER, VERTEX), (GL_FRAGMENT_SHADER, fragment)):
        shader = gl.glCreateShader(kind)
        src = ctypes.c_char_p(source)
        gl.glShaderSource(shader, 1, ctypes.byref(src), None)
        gl.glCompileShader(shader)
        ok = ctypes.c_int(0)
        gl.glGetShaderiv(shader, GL_COMPILE_STATUS, ctypes.byref(ok))
        if not ok.value:
            log = ctypes.create_string_buffer(2048)
            gl.glGetShaderInfoLog(shader, 2048, None, log)
            raise SystemExit("shader: %s" % log.value)
        gl.glAttachShader(program, shader)
    gl.glBindAttribLocation(program, 0, b"position")
    gl.glBindAttribLocation(program, 1, b"color")
    gl.glLinkProgram(program)
    return program


# ---------- scene (metres; screen centred at the origin in the z = 0 plane, viewer at +z) ----------

def grid_lines():
    """Grid on the five inner walls of a box behind the screen."""
    w, h, d = SCREEN_W / 2, SCREEN_H / 2, BOX_DEPTH
    out = []

    def line(a, b):
        for p in (a, b):
            shade = 0.35 + 0.65 * (1 + p[2] / d)  # brighter near the glass
            out.extend(p + (0.2 * shade, 0.8 * shade, 1.0 * shade))

    step = 0.1
    z = 0.0
    while z >= -d - 1e-6:  # rings around the box at each depth step
        line((-w, -h, z), (w, -h, z)); line((-w, h, z), (w, h, z))
        line((-w, -h, z), (-w, h, z)); line((w, -h, z), (w, h, z))
        z -= step
    x = -w
    while x <= w + 1e-6:  # floor, ceiling and back wall lines running along the depth
        line((x, -h, 0), (x, -h, -d)); line((x, h, 0), (x, h, -d)); line((x, -h, -d), (x, h, -d))
        x += step
    y = -h
    while y <= h + 1e-6:
        line((-w, y, 0), (-w, y, -d)); line((w, y, 0), (w, y, -d)); line((-w, y, -d), (w, y, -d))
        y += step
    return out


def cube(cx, cy, cz, size, color):
    s = size / 2
    faces = [  # (normal-ish shade, 4 corners)
        (1.0, [(-s, -s, s), (s, -s, s), (s, s, s), (-s, s, s)]),
        (0.5, [(s, -s, -s), (-s, -s, -s), (-s, s, -s), (s, s, -s)]),
        (0.75, [(-s, -s, -s), (-s, -s, s), (-s, s, s), (-s, s, -s)]),
        (0.75, [(s, -s, s), (s, -s, -s), (s, s, -s), (s, s, s)]),
        (0.9, [(-s, s, s), (s, s, s), (s, s, -s), (-s, s, -s)]),
        (0.6, [(-s, -s, -s), (s, -s, -s), (s, -s, s), (-s, -s, s)]),
    ]
    out = []
    for shade, quad in faces:
        for i in (0, 1, 2, 0, 2, 3):
            x, y, z = quad[i]
            out.extend((cx + x, cy + y, cz + z, color[0] * shade, color[1] * shade, color[2] * shade))
    return out


def strings_to_back(cubes):
    out = []
    for cx, cy, cz, _, _ in cubes:  # a thin string from each cube straight back to the wall
        for p in ((cx, cy, cz), (cx, cy, -BOX_DEPTH)):
            out.extend(p + (0.9, 0.9, 0.9))
    return out


CUBES = [  # x, y, z, size, colour (z < 0 is behind the glass, z > 0 pops out in front)
    (-0.45, 0.15, -0.9, 0.16, (1.0, 0.35, 0.3)),
    (0.35, -0.12, -0.5, 0.14, (0.3, 1.0, 0.45)),
    (-0.1, -0.2, -0.2, 0.12, (1.0, 0.85, 0.2)),
    (0.15, 0.18, 0.15, 0.10, (0.9, 0.4, 1.0)),
]


# ---------- maths ----------

def off_axis(eye, near=0.05, far=10.0):
    """Projection * view for an eye at (x, y, z) looking through the screen rectangle."""
    ex, ey, ez = eye
    left = (-SCREEN_W / 2 - ex) * near / ez
    right = (SCREEN_W / 2 - ex) * near / ez
    bottom = (-SCREEN_H / 2 - ey) * near / ez
    top = (SCREEN_H / 2 - ey) * near / ez
    a = (right + left) / (right - left)
    b = (top + bottom) / (top - bottom)
    c = -(far + near) / (far - near)
    d = -2 * far * near / (far - near)
    p = [[2 * near / (right - left), 0, a, 0],
         [0, 2 * near / (top - bottom), b, 0],
         [0, 0, c, d],
         [0, 0, -1, 0]]
    # view: translate by -eye; combine and store column-major for GL
    m = [[p[r][0], p[r][1], p[r][2], p[r][3] - (p[r][0] * ex + p[r][1] * ey + p[r][2] * ez)] for r in range(4)]
    return array.array("f", [m[r][col] for col in range(4) for r in range(4)])


def upload(data):
    buf = array.array("f", data)
    vbo = ctypes.c_uint(0)
    gl.glGenBuffers(1, ctypes.byref(vbo))
    gl.glBindBuffer(GL_ARRAY_BUFFER, vbo)
    address, count = buf.buffer_info()
    gl.glBufferData(GL_ARRAY_BUFFER, count * 4, address, GL_STATIC_DRAW)
    return vbo, count // 6


def draw_overlay(data):
    """Draws a few vertices (position + colour floats) straight from client memory."""
    buf = array.array("f", data)
    gl.glBindBuffer(GL_ARRAY_BUFFER, 0)
    address = buf.buffer_info()[0]
    gl.glVertexAttribPointer(0, 3, GL_FLOAT, 0, 24, ctypes.c_void_p(address))
    gl.glVertexAttribPointer(1, 3, GL_FLOAT, 0, 24, ctypes.c_void_p(address + 12))
    gl.glDrawArrays(GL_TRIANGLES, 0, len(data) // 6)


def draw(vbo, count, mode):
    gl.glBindBuffer(GL_ARRAY_BUFFER, vbo)
    gl.glVertexAttribPointer(0, 3, GL_FLOAT, 0, 24, ctypes.c_void_p(0))
    gl.glVertexAttribPointer(1, 3, GL_FLOAT, 0, 24, ctypes.c_void_p(12))
    gl.glDrawArrays(mode, 0, count)


def open_window():
    """Full-screen GLES window through LG's SDL2. Returns (window, context, width, height)."""
    if sdl.SDL_Init(SDL_INIT_VIDEO) != 0:
        raise SystemExit("SDL_Init: %s" % sdl.SDL_GetError())
    sdl.SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES)
    sdl.SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 2)
    sdl.SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 0)
    sdl.SDL_GL_SetAttribute(SDL_GL_DEPTH_SIZE, 16)
    window = sdl.SDL_CreateWindow(b"pane-tv", 0, 0, 1920, 1080, SDL_WINDOW_OPENGL | SDL_WINDOW_FULLSCREEN)
    if not window:
        raise SystemExit("SDL_CreateWindow: %s" % sdl.SDL_GetError())
    context = sdl.SDL_GL_CreateContext(window)
    if not context:
        raise SystemExit("SDL_GL_CreateContext: %s" % sdl.SDL_GetError())
    sdl.SDL_GL_SetSwapInterval(1)
    width, height = ctypes.c_int(), ctypes.c_int()
    sdl.SDL_GL_GetDrawableSize(window, ctypes.byref(width), ctypes.byref(height))
    print("GL: %s / %s / %s, drawable %dx%d" % (gl.glGetString(GL_VENDOR), gl.glGetString(GL_RENDERER),
                                                 gl.glGetString(GL_VERSION), width.value, height.value))
    sys.stdout.flush()
    return window, context, width.value, height.value


def setup_gl(width, height):
    """Compiles the shaders and sets the state the scene needs. Returns (program, mvp uniform)."""
    program = compile_program()
    gl.glUseProgram(program)
    mvp_location = gl.glGetUniformLocation(program, b"mvp")
    gl.glEnableVertexAttribArray(0)
    gl.glEnableVertexAttribArray(1)
    gl.glEnable(GL_DEPTH_TEST)
    gl.glViewport(0, 0, width, height)
    colour = [float(c) for c in os.environ.get("CLEAR_COLOR", "0,0,0.03").split(",")]
    gl.glClearColor(colour[0], colour[1], colour[2], 1.0)
    return program, mvp_location


def close_window(window, context):
    sdl.SDL_GL_DeleteContext(context)
    sdl.SDL_DestroyWindow(window)
    sdl.SDL_Quit()


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 15
    extra_cubes = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    layers = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    window, context, width, height = open_window()
    program, mvp_location = setup_gl(width, height)
    lines, line_count = upload(grid_lines() + strings_to_back(CUBES))
    solids = []
    for c in CUBES:
        solids.extend(cube(*c))
    for i in range(extra_cubes):  # small cubes scattered through the box
        solids.extend(cube(((i * 37) % 100) / 100.0 * 1.3 - 0.65, ((i * 61) % 100) / 100.0 * 0.7 - 0.35,
                           -((i * 17) % 100) / 100.0 * BOX_DEPTH, 0.03, (0.5, 0.7, 1.0)))
    solid, solid_count = upload(solids)
    print("%d triangles, %d line segments, %d full-screen lit layers" % (solid_count // 3, line_count // 2, layers))
    lit = compile_program(LIT_FRAGMENT) if layers else None
    quad, quad_count = upload([-1, -1, 0, 1, .5, .2, 1, -1, 0, .2, 1, .5, 1, 1, 0, .5, .2, 1,
                               -1, -1, 0, 1, .5, .2, 1, 1, 0, .5, .2, 1, -1, 1, 0, 1, 1, .2])
    identity = array.array("f", [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])

    event = ctypes.create_string_buffer(64)
    started = time.time()
    frames, window_frames, window_start, worst, work = 0, 0, started, 0.0, 0.0
    last = started
    while time.time() - started < seconds:
        while sdl.SDL_PollEvent(event):
            kind = ctypes.c_uint32.from_buffer_copy(event.raw[:4]).value
            if kind in (SDL_QUIT, SDL_KEYDOWN):
                seconds = 0
        frame_begin = time.time()
        t = frame_begin - started
        eye = (0.45 * math.sin(t * 0.8), 0.15 * math.sin(t * 0.53), 2.2 + 0.4 * math.sin(t * 0.31))
        gl.glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
        mvp = off_axis(eye)
        gl.glUniformMatrix4fv(mvp_location, 1, 0, mvp.buffer_info()[0])
        draw(lines, line_count, GL_LINES)
        draw(solid, solid_count, GL_TRIANGLES)
        if layers:
            gl.glDisable(GL_DEPTH_TEST)
            gl.glUseProgram(lit)
            gl.glUniformMatrix4fv(gl.glGetUniformLocation(lit, b"mvp"), 1, 0, identity.buffer_info()[0])
            for _ in range(layers):
                draw(quad, quad_count, GL_TRIANGLES)
            gl.glUseProgram(program)
            gl.glEnable(GL_DEPTH_TEST)
        gl.glFinish()
        work += time.time() - frame_begin
        sdl.SDL_GL_SwapWindow(window)
        now = time.time()
        worst = max(worst, now - last)
        last = now
        frames += 1
        window_frames += 1
        if now - window_start >= 2:
            print("%.1f fps (slowest frame %.0f ms, work %.1f ms/frame)" % (
                window_frames / (now - window_start), worst * 1000, work * 1000 / window_frames))
            sys.stdout.flush()
            window_frames, window_start, worst, work = 0, now, 0.0, 0.0
    print("average %.1f fps over %.1f s" % (frames / (time.time() - started), time.time() - started))
    close_window(window, context)


if __name__ == "__main__":
    main()
