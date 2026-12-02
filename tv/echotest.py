# Echo test: plays a speech clip on the TV through the audio engine while
# recording the raw mic, the echo reference, the canceller's output and the
# cleaned mic, and runs the conversation's voice detector on it (with and
# without the echo mask) to count speech it would wrongly take for yours.
# Usage (on the TV): python2.7 echotest.py speech.raw [out-prefix] [loop_extra_ms]
# tools/echo_report.py on the Mac then shows how much echo was removed.

from __future__ import print_function

import json
import sys
import time

import pulse
from audio import Audio, find_mic, level_db
from live import VoiceDetector

RATE = 24000
CHUNK = RATE * 2 // 10  # 100 ms, like GPT-Live's output chunks


def main():
    clip = open(sys.argv[1], "rb").read()
    prefix = sys.argv[2] if len(sys.argv) > 2 else "/tmp/echotest"
    extra = int(sys.argv[3]) if len(sys.argv) > 3 else 80

    plain, masked = VoiceDetector(10), VoiceDetector(10)
    starts = {"plain": 0, "masked": 0}

    def on_frame(clean, at, mic):
        db = level_db(clean)
        if plain.update(db, at) == "start":
            starts["plain"] += 1
        if audio.echo_possible(at):
            masked.mask()
        elif masked.update(db, at) == "start":
            starts["masked"] += 1

    audio = Audio(find_mic(), on_frame, loop_extra_ms=extra, record_prefix=prefix)
    audio.start()
    time.sleep(1.0)
    started = pulse.now_ms()
    for i in range(0, len(clip), CHUNK):
        # Deliver in real time, one 200 ms chunk at a time.
        audio.play(clip[i:i + CHUNK])
        due = started + (i + CHUNK) * 1000.0 / (RATE * 2)
        time.sleep(max(0, due - pulse.now_ms()) / 1000.0)
    time.sleep(1.5)
    audio.stop()
    stats = {
        "playbackLatencyMs": round(audio.playback_latency_ms, 1),
        "underruns": audio.underruns,
        "underrunMs": round(audio.underrun_ms),
        "refJumps": audio.ref_jumps,
        "refSlips": audio.ref_slips,
        "micFrames": audio.mic_frames,
        "falseStarts": starts["plain"],  # your speech detected during Penny-only playback, without the mask
        "falseStartsMasked": starts["masked"],  # ... and with it (should be 0)
    }
    print(json.dumps(stats))
    with open(prefix + ".json", "w") as f:
        json.dump(dict(stats, rate=RATE, loopExtraMs=extra), f)


if __name__ == "__main__":
    main()
