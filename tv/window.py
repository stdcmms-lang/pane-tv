# The head-tracked window: renders the scene from wherever your eyes are, as
# reported by facetrack (UDP on localhost), so the TV looks like a window.
# Runs on the TV's Python 2.7. Usage: python2.7 window.py [--seconds N]
#
# Geometry (metres): the screen is centred at the origin in the z = 0 plane,
# x to your right, y up, z towards you. The webcam sits centred on top of the
# screen, possibly tilted down. Settings live in window.json next to this file.

from __future__ import division, print_function

import array
import ctypes
import json
import math
import os
import socket
import struct
import sys
import time

import gltest
from gltest import gl, sdl

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS = {
    "cameraHfovDeg": 70.0,  # horizontal field of view at 640x480; refined by calibration
    "cameraY": 0.42,  # camera height above the screen centre (screen half-height + bezel)
    "cameraZ": 0.02,  # camera lens in front of the screen plane
    "cameraTiltDeg": 0.0,  # positive = tilted down
    "eyeSpacing": 0.063,  # your interpupillary distance; 63 mm is the adult average
    "predictMs": 60.0,  # extrapolate this far ahead to hide tracking + display lag
    "smoothing": 1.0,  # One Euro filter min cutoff (Hz): lower = steadier, more lag
    "defaultEye": [0.0, 0.0, 2.5],  # where to render from when nobody is tracked
}
SETTINGS_FILE = os.path.join(HERE, "window.json")
if os.path.exists(SETTINGS_FILE):
    SETTINGS.update(json.load(open(SETTINGS_FILE)))


# Remote keys through LG's SDL: OK arrives as Return; Back as AC_BACK or Escape.
KEYS_TOGGLE = (0x0D, 0x40000058)  # Return, keypad Enter
KEYS_QUIT = (0x1B, 0x4000010E)  # Escape, AC_BACK
SCANCODES_QUIT = (41, 270)


def status_quad(x, y, size, colour):
    """Two triangles in screen space (NDC), as position + colour floats."""
    h = size * 16 / 9  # keep it square on a 16:9 screen
    corners = [(x - size, y - h), (x + size, y - h), (x + size, y + h), (x - size, y - h), (x + size, y + h), (x - size, y + h)]
    out = []
    for cx, cy in corners:
        out.extend((cx, cy, 0.0) + colour)
    return out


class OneEuro(object):
    """One Euro filter: steady when you hold still, quick when you move."""

    def __init__(self, min_cutoff, beta=0.7, d_cutoff=1.0):
        self.min_cutoff, self.beta, self.d_cutoff = min_cutoff, beta, d_cutoff
        self.value = self.velocity = None
        self.last = None

    @staticmethod
    def _alpha(cutoff, dt):
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def update(self, x, t):
        if self.value is None:
            self.value, self.velocity, self.last = x, 0.0, t
            return x
        dt = max(t - self.last, 1e-3)
        self.last = t
        raw_velocity = (x - self.value) / dt
        a = self._alpha(self.d_cutoff, dt)
        self.velocity += a * (raw_velocity - self.velocity)
        a = self._alpha(self.min_cutoff + self.beta * abs(self.velocity), dt)
        self.value += a * (x - self.value)
        return self.value


def eye_position(packet):
    """Eye midpoint in screen coordinates from one facetrack packet."""
    width, height = packet["width"], packet["height"]
    focal = (width / 2) / math.tan(math.radians(SETTINGS["cameraHfovDeg"]) / 2)
    z_cam = focal * SETTINGS["eyeSpacing"] / max(packet["eyeDist"], 1.0)
    x_cam = (packet["eyeX"] - width / 2) * z_cam / focal  # image right
    y_cam = (packet["eyeY"] - height / 2) * z_cam / focal  # image down
    tilt = math.radians(SETTINGS["cameraTiltDeg"])
    down = y_cam * math.cos(tilt) + z_cam * math.sin(tilt)
    forward = z_cam * math.cos(tilt) - y_cam * math.sin(tilt)
    # The camera faces you, so its right is your left.
    return (-x_cam, SETTINGS["cameraY"] - down, SETTINGS["cameraZ"] + forward)


class Tracker(object):
    def __init__(self, port=5005):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", port))
        self.sock.setblocking(False)
        cutoff = SETTINGS["smoothing"]
        self.filters = [OneEuro(cutoff) for _ in range(3)]
        self.eye = tuple(SETTINGS["defaultEye"])
        self.last_seen = 0.0
        self.latest = None
        self.packets = 0
        self.rejected = 0
        self._jump = []  # measurements far from where we think you are, waiting for confirmation

    def _plausible(self, raw):
        """Rejects impossible positions, and sudden jumps unless the next few frames agree."""
        x, y, z = raw
        if not (0.3 < z < 6.0 and abs(x) < 3.0 and abs(y) < 2.5):
            return False
        if self.filters[0].value is None or time.time() - self.last_seen > 1.5:
            return True
        if max(abs(a - b) for a, b in zip(raw, self.eye)) < 0.5:
            self._jump = []
            return True
        # A jump: accept it only after 3 frames in a row land near each other (you really moved).
        if self._jump and max(abs(a - b) for a, b in zip(raw, self._jump[-1])) > 0.3:
            self._jump = []
        self._jump.append(raw)
        if len(self._jump) < 3:
            return False
        self._jump = []
        for f in self.filters:
            f.value = None
        return True

    def poll(self):
        """Reads every waiting packet; returns the eye position to render from now."""
        while True:
            try:
                data = self.sock.recv(1024)
            except socket.error:
                break
            packet = json.loads(data)
            self.packets += 1
            self.latest = packet
            if packet.get("found"):
                t = packet["capturedMs"] / 1000.0
                raw = eye_position(packet)
                if not self._plausible(raw):
                    self.rejected += 1
                    continue
                self.eye = tuple(f.update(v, t) for f, v in zip(self.filters, raw))
                self.last_seen = time.time()
        if time.time() - self.last_seen > 1.5:
            # Nobody tracked: drift back to the default viewpoint.
            target = SETTINGS["defaultEye"]
            self.eye = tuple(e + 0.05 * (d - e) for e, d in zip(self.eye, target))
            for f in self.filters:
                f.value = None
            return self.eye
        # Predict ahead along the filtered velocity to cover tracking and display lag.
        ahead = SETTINGS["predictMs"] / 1000.0
        return tuple(e + (f.velocity or 0.0) * ahead for e, f in zip(self.eye, self.filters))


def main():
    seconds = float(sys.argv[sys.argv.index("--seconds") + 1]) if "--seconds" in sys.argv else None
    window, context, width, height = gltest.open_window()
    program, mvp_location = gltest.setup_gl(width, height)
    lines, line_count = gltest.upload(gltest.grid_lines() + gltest.strings_to_back(gltest.CUBES))
    solids = []
    for c in gltest.CUBES:
        solids.extend(gltest.cube(*c))
    solid, solid_count = gltest.upload(solids)
    tracker = Tracker()
    identity = array.array("f", [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])
    event = ctypes.create_string_buffer(64)
    started = last_report = time.time()
    frames = 0
    running = True
    frozen = False
    eye = tuple(SETTINGS["defaultEye"])
    while running and (seconds is None or time.time() - started < seconds):
        while sdl.SDL_PollEvent(event):
            kind = ctypes.c_uint32.from_buffer_copy(event.raw[:4]).value
            if kind == gltest.SDL_QUIT:
                running = False
            elif kind == gltest.SDL_KEYDOWN:
                scancode, sym = struct.unpack_from("<ii", event.raw, 16)
                if sym in KEYS_TOGGLE:
                    frozen = not frozen
                    print("tracking %s" % ("frozen" if frozen else "on"))
                elif sym in KEYS_QUIT or scancode in SCANCODES_QUIT:
                    running = False
                else:
                    print("key: sym %#x scancode %d" % (sym, scancode))
                sys.stdout.flush()
        tracked = tracker.poll()
        if not frozen:
            eye = tracked
        gl.glClear(gltest.GL_COLOR_BUFFER_BIT | gltest.GL_DEPTH_BUFFER_BIT)
        mvp = gltest.off_axis(eye)
        gl.glUniformMatrix4fv(mvp_location, 1, 0, mvp.buffer_info()[0])
        gltest.draw(lines, line_count, gltest.GL_LINES)
        gltest.draw(solid, solid_count, gltest.GL_TRIANGLES)
        # Status dot along the bottom edge: follows your head left/right; green tracking,
        # yellow frozen, grey when nobody is found.
        tracking = time.time() - tracker.last_seen < 1.5
        colour = (1.0, 0.85, 0.1) if frozen else (0.2, 1.0, 0.3) if tracking else (0.5, 0.5, 0.5)
        gl.glUniformMatrix4fv(mvp_location, 1, 0, identity.buffer_info()[0])
        gl.glDisable(gltest.GL_DEPTH_TEST)
        dot_x = max(-0.95, min(0.95, tracked[0] / 1.0))
        gltest.draw_overlay(status_quad(dot_x, -0.93, 0.012, colour))
        gl.glEnable(gltest.GL_DEPTH_TEST)
        sdl.SDL_GL_SwapWindow(window)
        frames += 1
        now = time.time()
        if now - last_report >= 2:
            p = tracker.latest or {}
            print("%.0f fps | eye x %+.2f y %+.2f z %.2f m | %s%s, tracker %d packets (%d rejected), detect %s ms, frame age %s ms" % (
                frames / (now - last_report), tracked[0], tracked[1], tracked[2],
                "tracking" if now - tracker.last_seen < 1.5 else "no face", " (frozen)" if frozen else "",
                tracker.packets, tracker.rejected, p.get("detectMs"), round(p["sentMs"] - p["capturedMs"]) if p else None))
            sys.stdout.flush()
            frames, last_report, tracker.packets, tracker.rejected = 0, now, 0, 0
    gltest.close_window(window, context)


if __name__ == "__main__":
    main()
