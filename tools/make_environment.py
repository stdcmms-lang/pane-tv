#!/usr/bin/env python3
"""Turns a 360-degree photo panorama into the ball view's environment, app/environment.js.
tools/environment.json picks the panorama and how it is placed; tv/window.json's defaultEye is
where you usually stand. The panorama is infinitely far away and turned so that, from there, the
horizon crosses the screen at horizonY (metres from the screen centre) and the panorama column
forwardU is straight ahead. All directions in the output are in screen space (x right, y up,
z towards you), so the app uses them as they are.

  background: what the window shows, as a flat (gnomonic) image of the directions (tx, ty, -1),
              tx in tanX and ty in tanY: the app looks it up with one division per pixel.
  cube:       six faces of the whole panorama (+X, -X, +Y, -Y, +Z, -Z, WebGL layout) for the
              mirror sphere's reflections, and for the window's view past the background's edges.
  sun:        the sun's direction and colour, found in the HDR copy of the panorama.

Usage: python3 -I tools/make_environment.py [--preview DIR]   (needs numpy and Pillow)
"""
import argparse
import base64
import io
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
Image.MAX_IMAGE_PIXELS = None  # the panoramas are large, and ours


def read_hdr(path):
    """Radiance .hdr (new-style run-length encoding) -> float32 RGB array, top row first."""
    data = path.read_bytes()
    start = data.index(b'\n\n') + 2
    end = data.index(b'\n', start)
    axis_y, height, axis_x, width = data[start:end].split()
    assert (axis_y, axis_x) == (b'-Y', b'+X'), 'unsupported HDR orientation'
    height, width, pos = int(height), int(width), end + 1
    rgbe = np.zeros((height, width, 4), np.uint8)
    for y in range(height):
        assert data[pos:pos + 2] == b'\x02\x02' and data[pos + 2] << 8 | data[pos + 3] == width, 'unsupported HDR encoding'
        pos += 4
        for channel in range(4):
            row, x = rgbe[y, :, channel], 0
            while x < width:
                count = data[pos]
                if count > 128:  # a run of one value
                    count -= 128
                    row[x:x + count] = data[pos + 1]
                    pos += 2
                else:            # literal values
                    row[x:x + count] = np.frombuffer(data, np.uint8, count, pos + 1)
                    pos += 1 + count
                x += count
    exponent = rgbe[..., 3].astype(np.int32)
    scale = np.where(exponent > 0, np.ldexp(1.0, exponent - 136), 0.0).astype(np.float32)
    return rgbe[..., :3].astype(np.float32) * scale[..., None]


def find_sun(hdr):
    """Panorama (u, v) of the sun and its colour: the brightness-weighted centre of the brightest spot."""
    lum = hdr @ np.array([0.2126, 0.7152, 0.0722], np.float32)
    height, width = lum.shape
    y, x = np.unravel_index(np.argmax(lum), lum.shape)
    ys, xs = np.mgrid[max(0, y - 20):min(height, y + 21), x - 20:x + 21]
    xs %= width
    weight = lum[ys, xs] * (lum[ys, xs] > 0.1 * lum[y, x])
    u = (x + (((xs - x + width // 2) % width - width // 2) * weight).sum() / weight.sum() + 0.5) / width
    v = ((ys * weight).sum() / weight.sum() + 0.5) / height
    colour = (hdr[ys, xs] * weight[..., None]).sum((0, 1))
    return u % 1.0, v, colour / colour.max(), float(lum[y, x])


class Placement:
    """Screen-space directions <-> panorama coordinates."""

    def __init__(self, forward_u, eye, horizon_y):
        self.forward_u = forward_u
        # Tilt the world so the line from the eye to (0, horizonY, 0) on the glass is level.
        self.pitch = math.atan2(eye[1] - horizon_y, eye[2])

    def to_uv(self, d):
        """Directions (..., 3) in screen space -> panorama u (wraps) and v (0 top, 1 bottom)."""
        c, s = math.cos(self.pitch), math.sin(self.pitch)
        x, y, z = d[..., 0], d[..., 1] * c - d[..., 2] * s, d[..., 1] * s + d[..., 2] * c
        length = np.sqrt(x * x + y * y + z * z)
        lon, lat = np.arctan2(x, -z), np.arcsin(np.clip(y / length, -1, 1))
        return (self.forward_u + lon / (2 * math.pi)) % 1.0, 0.5 - lat / math.pi

    def from_uv(self, u, v):
        lon, lat = (u - self.forward_u) * 2 * math.pi, (0.5 - v) * math.pi
        x, y, z = math.cos(lat) * math.sin(lon), math.sin(lat), -math.cos(lat) * math.cos(lon)
        c, s = math.cos(self.pitch), math.sin(self.pitch)
        return [x, y * c + z * s, -y * s + z * c]


def sample(image, u, v):
    """Bilinear lookup in an equirectangular uint8 image; u wraps around."""
    height, width = image.shape[:2]
    x, y = u * width - 0.5, np.clip(v * height - 0.5, 0, height - 1)
    x0, y0 = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    fx, fy = (x - x0)[..., None], (y - y0)[..., None]
    x0 %= width
    x1, y1 = (x0 + 1) % width, np.minimum(y0 + 1, height - 1)
    top = image[y0, x0] * (1 - fx) + image[y0, x1] * fx
    bottom = image[y1, x0] * (1 - fx) + image[y1, x1] * fx
    return np.clip(top * (1 - fy) + bottom * fy + 0.5, 0, 255).astype(np.uint8)


def render(image, placement, directions):
    out = np.empty(directions.shape[:2] + (3,), np.uint8)
    for row in range(0, len(directions), 256):  # in strips: keeps memory modest
        out[row:row + 256] = sample(image, *placement.to_uv(directions[row:row + 256]))
    return out


def cube_face(face, size):
    """Directions for each texel of a WebGL cube face; row 0 is the top of the uploaded image."""
    t, s = np.mgrid[0:size, 0:size].astype(np.float64)
    sc, tc = 2 * (s + 0.5) / size - 1, 2 * (t + 0.5) / size - 1
    one = np.ones_like(sc)
    return np.stack({
        '+x': (one, -tc, -sc), '-x': (-one, -tc, sc), '+y': (sc, one, tc),
        '-y': (sc, -one, -tc), '+z': (sc, -tc, one), '-z': (-sc, -tc, -one)}[face], -1)


def jpeg(pixels, quality):
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, 'JPEG', quality=quality, optimize=True, progressive=False)
    return buf.getvalue()


def data_uri(data):
    return 'data:image/jpeg;base64,' + base64.b64encode(data).decode()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--preview', type=Path, help='also write the images here as .jpg files')
    args = parser.parse_args()
    spec = json.loads((ROOT / 'tools/environment.json').read_text())
    eye = json.loads((ROOT / 'tv/window.json').read_text())['defaultEye']
    placement = Placement(spec['forwardU'], eye, spec['horizonY'])

    panorama = np.asarray(Image.open(ROOT / spec['panorama']).convert('RGB'))
    (tx0, tx1), (ty0, ty1), density = spec['tanX'], spec['tanY'], spec['pixelsPerTan']
    width, height = round((tx1 - tx0) * density), round((ty1 - ty0) * density)
    tx = tx0 + (np.arange(width) + 0.5) / width * (tx1 - tx0)
    ty = ty1 - (np.arange(height) + 0.5) / height * (ty1 - ty0)  # top row first
    grid_x, grid_y = np.meshgrid(tx, ty)
    background = render(panorama, placement, np.stack([grid_x, grid_y, -np.ones_like(grid_x)], -1))

    # Reflections need far fewer pixels: shrink the panorama first so the faces don't alias.
    size = spec['cubeSize']
    small = np.asarray(Image.fromarray(panorama).resize((4 * size, 2 * size), Image.LANCZOS))
    faces = [render(small, placement, cube_face(f, size)) for f in ('+x', '-x', '+y', '-y', '+z', '-z')]

    sun_u, sun_v, sun_colour, peak = find_sun(read_hdr(ROOT / spec['hdr']))
    sun = placement.from_uv(sun_u, sun_v)

    images = [jpeg(background, spec['quality'])] + [jpeg(f, spec['quality']) for f in faces]
    env = {
        'credit': spec['credit'], 'tanX': [tx0, tx1], 'tanY': [ty0, ty1],
        'sun': [round(c, 4) for c in sun], 'sunColor': [round(float(c), 3) for c in sun_colour],
        'background': data_uri(images[0]), 'cube': [data_uri(i) for i in images[1:]]}
    out = ROOT / 'app/environment.js'
    out.write_text('// Generated by tools/make_environment.py from %s. %s.\nvar ENVIRONMENT = %s;\n' % (
        spec['panorama'], spec['credit'], json.dumps(env, separators=(',', ':'))))
    print('%s: background %dx%d (%.1f MB), cube %d px (%.2f MB), sun u=%.3f v=%.3f -> %s, peak %.0f' % (
        out.relative_to(ROOT), width, height, len(images[0]) / 1e6, size, sum(map(len, images[1:])) / 1e6,
        sun_u, sun_v, env['sun'], peak))
    if args.preview:
        args.preview.mkdir(parents=True, exist_ok=True)
        for name, data in zip(['background', '+x', '-x', '+y', '-y', '+z', '-z'], images):
            (args.preview / (name + '.jpg')).write_bytes(data)


if __name__ == '__main__':
    main()
