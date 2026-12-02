# Finds the sweeps from tv/calibrate.py in the TV microphone recording.
# Usage (on the Mac): python3 tools/calibration.py calibration.raw calibration.json

import json
import sys

import numpy as np

raw_path, meta_path = sys.argv[1], sys.argv[2]
meta = json.load(open(meta_path))
rate = meta["rate"]
sweep = np.array(meta["sweep"], dtype=float)
mic = np.frombuffer(open(raw_path, "rb").read(), dtype="<i2").astype(float)


def sample_at(ms):
    return int(round((ms - meta["offsetMs"]) * rate / 1000.0))


loops = []
for n, click in enumerate(meta["clicks"]):
    start = sample_at(click["writeMs"])
    window = mic[start:start + rate + len(sweep)]
    corr = np.correlate(window, sweep, "valid")
    energy = np.sqrt(np.convolve(window**2, np.ones(len(sweep)), "valid")) * np.linalg.norm(sweep) + 1e-9
    score = corr / energy
    best = int(np.argmax(score))
    others = np.delete(score, range(max(best - 240, 0), best + 240))
    loop_ms = best * 1000.0 / rate
    found = score[best] > 0.3 and score[best] > 2 * np.max(np.abs(others))
    if found:
        loops.append(loop_ms)
    print(
        "sweep %d: loop %6.1f ms  score %.2f (runner-up %.2f)%s  playback buffer %.1f ms -> after it %.1f ms"
        % (n + 1, loop_ms, score[best], np.max(np.abs(others)), "" if found else "  [not found]",
           click["playbackLatencyMs"], loop_ms - click["playbackLatencyMs"])
    )

if loops:
    loops.sort()
    print("loop (written -> back in our mic stream): median %.1f ms, spread %.1f ms, %d/%d found"
          % (loops[len(loops) // 2], loops[-1] - loops[0], len(loops), len(meta["clicks"])))
