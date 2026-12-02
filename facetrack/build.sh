#!/bin/bash
# Cross-compiles facetrack for the TV (ARMv7 hard-float, glibc 2.28) with Zig.
# The TV's loader is /lib/ld-linux.so.3 rather than the usual ld-linux-armhf.so.3,
# so the binary is pointed at it, and its library list is patched to name the
# loader the same way; otherwise the loader gets loaded twice and crashes.
set -euo pipefail
cd "$(dirname "$0")"
SRC=../third_party/libfacedetection/src
# libfacedetection (BSD-3-Clause) is fetched on first build, at the commit this was built and tested with.
if [ ! -f "$SRC/facedetectcnn.cpp" ]; then
  git clone --quiet https://github.com/ShiqiYu/libfacedetection.git ../third_party/libfacedetection
  git -C ../third_party/libfacedetection checkout --quiet acf7b254121927e7dced30e233a2e03119f28ea2
fi
zig c++ -target arm-linux-gnueabihf.2.28 -mcpu=cortex_a55 -O3 -s -D_ENABLE_NEON \
  -I. -I"$SRC" -I../third_party/libjpeg-turbo-2.0.0 -Wl,--dynamic-linker=/lib/ld-linux.so.3 -o facetrack \
  facetrack.cpp "$SRC/facedetectcnn.cpp" "$SRC/facedetectcnn-data.cpp" "$SRC/facedetectcnn-model.cpp"
python3 -I - facetrack <<'EOF'
import sys
path = sys.argv[1]
data = open(path, "rb").read()
old, new = b"ld-linux-armhf.so.3\0", b"ld-linux.so.3\0"
count = data.count(old)
data = data.replace(old, new.ljust(len(old), b"\0"))
open(path, "wb").write(data)
print("facetrack built (patched %d loader reference%s)" % (count, "" if count == 1 else "s"))
EOF
