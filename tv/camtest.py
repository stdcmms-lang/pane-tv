# Lists the webcam's formats, then captures for a few seconds and saves one frame.
# Usage (on the TV): python2.7 camtest.py [width height [format [seconds]]]

from __future__ import division, print_function

import sys
import time

from v4l2 import Camera

camera = Camera()
cap = camera.capability()
print("%s (%s) on %s" % (cap.card, cap.driver, cap.bus_info))
for name, description, sizes in camera.formats():
    print("%s %s: %s" % (name, description, ", ".join("%dx%d@%s" % (w, h, "/".join("%g" % r for r in rates)) for w, h, rates in sizes)))

width = int(sys.argv[1]) if len(sys.argv) > 2 else 1280
height = int(sys.argv[2]) if len(sys.argv) > 2 else 720
pixel_format = sys.argv[3] if len(sys.argv) > 3 else "MJPG"
seconds = float(sys.argv[4]) if len(sys.argv) > 4 else 3
camera.start(width, height, pixel_format)
print("capturing %dx%d %s at %g fps" % (camera.width, camera.height, camera.pixel_format, camera.fps))
started = time.time()
frames, sizes, ages = 0, [], []
frame = None
while time.time() - started < seconds:
    frame, stamp, sequence = camera.read()
    frames += 1
    sizes.append(len(frame))
print("%d frames in %.1f s = %.1f fps, %d KB per frame" % (frames, time.time() - started, frames / (time.time() - started),
                                                         sum(sizes) // len(sizes) // 1024))
camera.close()
ext = ".jpg" if pixel_format == "MJPG" else ".raw"
with open("/tmp/cam" + ext, "wb") as f:
    f.write(frame)
print("saved /tmp/cam" + ext)
