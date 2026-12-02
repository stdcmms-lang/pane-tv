# Microphone in, TV speakers out, with echo cancellation in between.
#
# Two threads, each paced by its own sound card:
#   playback: writes one 10 ms frame at a time to the TV speakers, silence when
#             there's nothing queued, so the stream never stops and the echo
#             canceller always has a continuous reference. GPT-Live sends audio
#             continuously (a 100 ms chunk every ~100 ms, mostly silence), so the
#             queue works as a jitter buffer: it holds a small target depth,
#             adjusted only during silence.
#   capture:  reads one 10 ms frame from the USB mic, pairs it with the audio
#             that was playing when this sound left the speakers, and removes it.
#
# The pairing is placed once, from PulseAudio's timing reports at the start, and
# then kept by counting samples: the reports drift by ~50 ms over the first
# seconds while the echo itself stays put (measured with tools/echo_report.py),
# and any move during speech would break the canceller's filter. It is re-placed
# only if the reports disagree by more than 150 ms for a whole second (samples
# were really lost somewhere).

from __future__ import division

import array
import math
import subprocess
import threading
from collections import deque

import pulse
from speex import EchoCanceller

SINK = b"pcm_output"


def find_mic():
    out = subprocess.check_output(["pactl", "list", "short", "sources"]).decode()
    for line in out.splitlines():
        name = line.split("\t")[1]
        if name.startswith("alsa_input.usb-"):
            return name
    return None


def is_silent(frame):
    samples = array.array("h", frame)
    return not samples or max(max(samples), -min(samples)) < 33  # below about -60 dBFS


def first_sound_ms(pcm, rate):
    """Offset of the first 10 ms with sound in a chunk, or None if it's all silence."""
    step = rate // 100 * 2
    for i in range(0, len(pcm), step):
        if not is_silent(pcm[i:i + step]):
            return i * 1000 // (rate * 2)
    return None


def rms(frame):
    """Loudness of 16-bit samples, 0 (silence) .. 1 (full scale)."""
    samples = array.array("h", frame)
    return math.sqrt(sum(v * v for v in samples) / float(len(samples))) / 32768.0 if samples else 0.0


def level_db(frame):
    samples = array.array("h", frame)
    if not samples:
        return -100.0
    power = sum(v * v for v in samples) / len(samples)
    return 10 * math.log10(power / (32768.0 * 32768.0)) if power > 0 else -100.0


class Audio(object):
    def __init__(self, mic_name, on_frame, rate=24000, frame_ms=10, playback_ms=50, jitter_ms=40,
                 loop_extra_ms=80, echo_tail_ms=150, max_queue_ms=10000, record_prefix=None,
                 lead_ms=30, echo_mask_ms=350):
        """on_frame(clean, at, raw) is called from the capture thread for every mic
        frame (at = ms when it arrived); it must return quickly.

        loop_extra_ms is the part of the speaker->mic loop that PulseAudio doesn't
        report: LG's sound processing, the air, the wireless mic and USB capture.
        lead_ms: the reference reaches the canceller this much ahead of its echo.
        echo_mask_ms: how long after reply audio is due at the mic its echo may still
        be heard (room decay plus a margin for timing error); see echo_possible().
        """
        self.rate = rate
        self.frame = rate * frame_ms // 1000
        self.frame_bytes = self.frame * 2
        self.frame_ms = frame_ms
        self.playback_ms = playback_ms
        self.jitter_ms = jitter_ms  # target queue low point; grows after a gap in speech
        self.min_jitter_ms = jitter_ms  # ... and shrinks back to this after long gap-free speech
        self._supplied_ms = 0  # reply audio played since the last gap or cushion change
        self.loop_extra_ms = loop_extra_ms
        self.lead_ms = lead_ms
        self.echo_tail_ms = echo_tail_ms
        self.echo_mask_ms = echo_mask_ms
        self.max_queue_bytes = max_queue_ms * rate * 2 // 1000
        self.mic_name = mic_name
        self.on_frame = on_frame
        self.silence = b"\0" * self.frame_bytes
        self.echo = EchoCanceller(rate, self.frame, echo_tail_ms, keep_aec_output=bool(record_prefix))
        self.record_prefix = record_prefix

        self._lock = threading.Lock()
        self._queue = bytearray()  # reply audio waiting to be played
        self._running = False
        self._threads = []

        # Everything written to the speakers during the last second: the echo reference.
        self._ref = bytearray()
        self._ref_base = 0  # sample index of _ref[0]
        self._written = 0  # samples written to the speakers so far
        self._anchor = None  # (ms, samples written, PulseAudio latency ms) from the latest query
        self._ref_pos = None  # sample index where the next reference frame starts
        self._far_frames = 0  # consecutive frames the timing reports put the reference > 150 ms away
        self.echo_until = 0  # ms on the mic's timeline until which reply audio may be echoing

        # Playback state and counters, read by the session for logging.
        self.speaking = False  # the reply is audible (sound within the last 300 ms)
        self._last_sound_at = None
        self.playback_latency_ms = float(playback_ms)
        # When the first sound of the current stretch of reply audio reaches our mic
        # stream: the same timeline as the mic frames' timestamps.
        self.reply_heard_at = None
        self.underruns = 0  # the queue ran dry in the middle of speech
        self.underrun_ms = 0.0
        self.trimmed_ms = 0  # silence dropped to bring the queue back to its target
        self.padded_ms = 0  # silence inserted to build the queue up to its target
        self._dry_since = None
        self._depths = deque()  # [ms, queued bytes] over the last 200 ms
        self.dropped_ms = 0.0
        self.discarded_ms = 0.0
        self.ref_jumps = 0
        self.ref_slips = 0  # net reference corrections, in samples (+ skip ahead, - go back)
        self.mic_frames = 0
        self.trace = None  # set to a list to record the reference alignment, for debugging
        self.muted_output = False  # set by the session: discard reply audio (remote "stop")
        self.on_reply_start = None  # called (heard_at, started_at) from the playback thread
        # Called (rms) from the playback thread for every 10 ms of reply audio, at about the
        # moment it comes out of the speakers (PulseAudio's buffer plus LG's sound processing).
        self.on_output_level = None
        self._levels = deque()

    # ---------- called by the session ----------

    def start(self):
        subprocess.call(["pactl", "set-source-mute", self.mic_name, "0"])
        self._mic = pulse.Stream(pulse.PA_STREAM_RECORD, self.mic_name.encode(), b"pane-tv mic", self.rate,
                                 fragment_ms=self.frame_ms)
        self._speaker = pulse.Stream(pulse.PA_STREAM_PLAYBACK, SINK, b"pane-tv voice", self.rate,
                                     latency_ms=self.playback_ms, fragment_ms=self.frame_ms)
        self._files = None
        if self.record_prefix:
            self._files = [open(self.record_prefix + suffix, "wb") for suffix in (".mic.raw", ".ref.raw", ".clean.raw", ".aec.raw")]
        self._running = True
        self._threads = [threading.Thread(target=self._playback_loop, name="playback"),
                         threading.Thread(target=self._capture_loop, name="capture")]
        for thread in self._threads:
            thread.daemon = True
            thread.start()

    def play(self, pcm):
        """Queues reply audio (s16le mono at self.rate)."""
        with self._lock:
            if self.muted_output:
                self.discarded_ms += len(pcm) * 1000 / (self.rate * 2)
                return
            self._queue.extend(pcm)
            overflow = len(self._queue) - self.max_queue_bytes
            if overflow > 0:
                del self._queue[:overflow]
                self.dropped_ms += overflow * 1000 / (self.rate * 2)

    def queued_ms(self):
        with self._lock:
            return len(self._queue) * 1000 / (self.rate * 2)

    def echo_possible(self, at):
        """Whether reply audio may still be echoing into the mic frame captured at `at`."""
        return at <= self.echo_until

    def discard_queued(self):
        """Drops reply audio we haven't handed to PulseAudio yet. The ~50 ms
        already in PulseAudio's buffer still plays, which keeps the echo
        reference exact."""
        with self._lock:
            self.discarded_ms += len(self._queue) * 1000 / (self.rate * 2)
            del self._queue[:]
            self._dry_since = None  # a later reply doesn't inherit a gap from this one

    def stop(self):
        self._running = False
        for thread in self._threads:
            thread.join(1.0)
        self._mic.close()
        self._speaker.close()
        self.echo.close()
        if self._files:
            for f in self._files:
                f.close()

    # ---------- playback thread ----------

    def _next_frame(self):
        """Returns (frame, has_sound); or (None, "pad") while it builds the cushion
        back up during silence; or (None, "dry") when nothing has arrived.

        Chunks arrive every ~100 ms, so the queue depth is a sawtooth. Its low
        point over the last 200 ms is our margin against a late chunk; it is
        steered to jitter_ms by adding or dropping silence, never in speech.
        """
        target = self.jitter_ms * self.rate * 2 // 1000
        now = pulse.now_ms()
        with self._lock:
            have = len(self._queue)
            self._depths.append([now, have])
            while now - self._depths[0][0] > 200:
                self._depths.popleft()
            margin = min(depth for _, depth in self._depths)
            if have < self.frame_bytes:
                return None, "dry"
            head = bytes(self._queue[:self.frame_bytes])
            silent = is_silent(head)
            quiet = silent and not self.speaking
            if quiet and margin < target:
                self._shift_depths(self.frame_bytes)
                self.padded_ms += self.frame_ms
                return None, "pad"
            del self._queue[:self.frame_bytes]
            if quiet and margin > target + 3 * self.frame_bytes and is_silent(bytes(self._queue[:self.frame_bytes])):
                del self._queue[:self.frame_bytes]  # catch up: skip one more 10 ms of silence
                self._shift_depths(-self.frame_bytes)
                self.trimmed_ms += self.frame_ms
        return head, not silent

    def _shift_depths(self, delta):
        # After adding or dropping a frame, the recent depths would all have been that much different.
        for entry in self._depths:
            entry[1] += delta

    def _playback_loop(self):
        while self._running:
            frame, info = self._next_frame()
            now = pulse.now_ms()
            if frame is None:
                frame, sound = self.silence, False
                if info == "dry" and self.speaking and self._dry_since is None:
                    self._dry_since = now  # ran dry mid-speech
            else:
                sound = info
                if self._dry_since is not None:
                    # A gap only if the speech carries on after it; running dry as a reply ends (and
                    # the next audio coming much later) is not one.
                    if sound and now - self._dry_since < 2000:
                        self.underruns += 1
                        self.underrun_ms += now - self._dry_since
                        self.jitter_ms = min(self.jitter_ms + 20, 200)
                        self._supplied_ms = 0
                    self._dry_since = None
                if sound:
                    self._supplied_ms += self.frame_ms
                    if self._supplied_ms >= 20000 and self.jitter_ms > self.min_jitter_ms:
                        self.jitter_ms -= 10  # 20 s of reply audio without a gap: try a smaller cushion again
                        self._supplied_ms = 0
            if sound:
                if self._last_sound_at is None or now - self._last_sound_at > 300:
                    # A new stretch of speech: it plays once what's ahead of it in
                    # PulseAudio has played.
                    self.reply_heard_at = now + self.playback_latency_ms + self.loop_extra_ms
                    if self.on_reply_start:
                        self.on_reply_start(self.reply_heard_at, now)
                self._last_sound_at = now
                # Its echo reaches the mic once PulseAudio and LG have played it, then the room rings on.
                self.echo_until = max(self.echo_until, now + self.playback_latency_ms + self.loop_extra_ms
                                      + self.frame_ms + self.echo_mask_ms)
            self.speaking = self._last_sound_at is not None and now - self._last_sound_at <= 300
            self._speaker.write(frame)
            if self.on_output_level:
                self._levels.append((now + self.playback_latency_ms + 30, rms(frame) if sound else 0.0))
                while self._levels and self._levels[0][0] <= now:
                    self.on_output_level(self._levels.popleft()[1])
            with self._lock:
                self._ref.extend(frame)
                excess = len(self._ref) - self.rate * 2  # keep one second
                if excess > 0:
                    del self._ref[:excess]
                    self._ref_base += excess // 2
                self._written += self.frame
            if (self._written // self.frame) % 5 == 0:
                try:
                    latency = self._speaker.latency_us() / 1000.0
                except pulse.PulseError:
                    continue
                # Measured right after a write: the newest sample is `latency` ms from the speaker.
                self._anchor = (pulse.now_ms(), self._written, latency)
                self.playback_latency_ms += 0.2 * (latency - self.playback_latency_ms)

    # ---------- capture thread ----------

    def _speaker_sample_at(self, ms):
        """Index of the sample leaving PulseAudio at time ms (estimate)."""
        at, written, latency = self._anchor
        return written - (latency - (ms - at)) * self.rate / 1000.0

    def _reference(self, captured_at):
        if self._anchor is None:
            return self.silence
        # This mic frame holds sound from the last 10 ms before it was delivered;
        # that sound left PulseAudio loop_extra_ms earlier. Hand the canceller the
        # reference lead_ms early (a later sample), so the echo lands inside its filter.
        start = self._speaker_sample_at(captured_at - self.frame_ms - self.loop_extra_ms) + self.lead_ms * self.rate / 1000.0
        if self.trace is not None:
            self.trace.append((captured_at, start, self._ref_pos, self._anchor[0], self._anchor[1], self._anchor[2]))
        far = self._ref_pos is not None and abs(start - self._ref_pos) > 0.15 * self.rate
        self._far_frames = self._far_frames + 1 if far else 0
        if self._ref_pos is None or self._far_frames >= 1000 // self.frame_ms:
            if self._ref_pos is not None:
                self.ref_jumps += 1
                self.ref_slips += int(round(start)) - self._ref_pos
                self.echo.reset()  # what it learned describes the old alignment
            self._ref_pos = int(round(start))
            self._far_frames = 0
        with self._lock:
            offset = (self._ref_pos - self._ref_base) * 2
            chunk = bytes(self._ref[max(offset, 0):max(offset + self.frame_bytes, 0)])
        self._ref_pos += self.frame
        if offset < 0:
            chunk = self.silence[:min(-offset, self.frame_bytes)] + chunk
        return (chunk + self.silence)[:self.frame_bytes]

    def _capture_loop(self):
        while self._running:
            try:
                mic = self._mic.read(self.frame_bytes)
            except pulse.PulseError:
                if self._running:
                    raise
                return
            at = pulse.now_ms()
            reference = self._reference(at)
            clean = self.echo.process(mic, reference)
            self.mic_frames += 1
            if self._files:
                self._files[0].write(mic)
                self._files[1].write(reference)
                self._files[2].write(clean)
                self._files[3].write(self.echo.aec_output)
            self.on_frame(clean, at, mic)
