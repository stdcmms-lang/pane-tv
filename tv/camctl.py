# Lists or sets the USB webcam's controls (pan, tilt, zoom, focus, exposure...).
# Usage (on the TV): python2.7 camctl.py            list controls and formats
#                    python2.7 camctl.py NAME VALUE  set one, e.g. "Pan, Absolute" 0

from __future__ import print_function

import sys

from v4l2 import Camera

camera = Camera()
cap = camera.capability()
print("%s (%s)" % (cap.card, cap.bus_info))
controls = camera.controls()
if len(sys.argv) == 3:
    match = [c for c in controls if c[1].lower() == sys.argv[1].lower()]
    if not match:
        raise SystemExit("no control named %r" % sys.argv[1])
    camera.set_control(match[0][0], int(sys.argv[2]))
    controls = camera.controls()
for cid, name, lo, hi, step, default, current in controls:
    print("%-32s %8s  (range %d..%d step %d, default %d)  id %#x" % (name, current, lo, hi, step, default, cid))
for name, description, sizes in camera.formats():
    print("%s: %s" % (name, ", ".join("%dx%d@%s" % (w, h, "/".join("%g" % r for r in rates)) for w, h, rates in sizes)))
camera.close()
