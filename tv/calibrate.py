# Records the TV's speaker -> microphone loop: plays six 100 ms sweeps on the TV
# speakers while recording the microphone. tools/calibration.py finds them.
# Usage (on the TV): python2.7 calibrate.py [mic-source] [out-prefix]

from __future__ import print_function

import json
import math
import struct
import subprocess
import sys
import threading

import pulse

RATE = 24000
FRAME = 240  # 10 ms
CLICKS = 6
SPACING_FRAMES = 70  # 700 ms between clicks
SINK = b"pcm_output"


def find_mic():
    out = subprocess.check_output(["pactl", "list", "short", "sources"]).decode()
    for line in out.splitlines():
        name = line.split("\t")[1]
        if name.startswith("alsa_input.usb-"):
            return name
    raise SystemExit("No USB microphone source found")


SWEEP_FRAMES = 10  # 100 ms


def sweep():
    # A 300 Hz -> 5 kHz sweep with short fades: long enough to stand out from
    # room noise, and its correlation peak is sharp.
    length = FRAME * SWEEP_FRAMES
    f0, f1 = 300.0, 5000.0
    samples = []
    for i in range(length):
        t = float(i) / RATE
        phase = 2 * math.pi * (f0 * t + (f1 - f0) * t * t * RATE / (2.0 * length))
        fade = min(1.0, i / 120.0, (length - i) / 120.0)
        samples.append(int(10000 * fade * math.sin(phase)))
    return samples


def main():
    mic_name = sys.argv[1] if len(sys.argv) > 1 else find_mic()
    prefix = sys.argv[2] if len(sys.argv) > 2 else "/tmp/calibration"
    subprocess.call(["pactl", "set-source-mute", mic_name, "0"])

    mic = pulse.Stream(pulse.PA_STREAM_RECORD, mic_name.encode(), b"calibration-mic", RATE)
    speaker = pulse.Stream(pulse.PA_STREAM_PLAYBACK, SINK, b"calibration-speaker", RATE, latency_ms=40)

    recorded = bytearray()
    reads = []  # (ms when read returned, samples recorded so far)
    running = [True]

    def record():
        while running[0]:
            recorded.extend(mic.read(FRAME * 2))
            reads.append((pulse.now_ms(), len(recorded) // 2))

    thread = threading.Thread(target=record)
    thread.start()

    silence = b"\0" * (FRAME * 2)
    pattern = sweep()
    frames = [struct.pack("<%dh" % FRAME, *pattern[i:i + FRAME]) for i in range(0, len(pattern), FRAME)]
    clicks = []
    for n in range(100 + CLICKS * SPACING_FRAMES):
        frame = silence
        step = (n - 100) % SPACING_FRAMES
        if n >= 100 and step < SWEEP_FRAMES:
            frame = frames[step]
            if step == 0:
                clicks.append({"writeMs": pulse.now_ms(), "playbackLatencyMs": speaker.latency_us() / 1000.0})
        speaker.write(frame)
    for _ in range(60):
        speaker.write(silence)
    running[0] = False
    thread.join()
    mic.close()
    speaker.close()

    # Lower envelope of read times: when each recorded sample reached us.
    offset = min(t - count * 1000.0 / RATE for t, count in reads)
    for c in clicks:
        c["writeMs"] = round(c["writeMs"], 1)
        c["playbackLatencyMs"] = round(c["playbackLatencyMs"], 1)
    with open(prefix + ".raw", "wb") as f:
        f.write(bytes(recorded))
    with open(prefix + ".json", "w") as f:
        json.dump({"rate": RATE, "offsetMs": offset, "clicks": clicks, "sweep": pattern}, f)
    print("saved %s.raw and %s.json: run tools/calibration.py on the Mac" % (prefix, prefix))


if __name__ == "__main__":
    main()
