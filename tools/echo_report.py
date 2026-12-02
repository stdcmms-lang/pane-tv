# How well the TV's echo canceller worked in an echotest.py recording.
# Usage (on the Mac): python3 tools/echo_report.py /path/to/echotest   (prefix of the .raw files)

import sys

import numpy as np

prefix = sys.argv[1]
rate = 24000


def load(suffix):
    return np.frombuffer(open(prefix + suffix, "rb").read(), dtype="<i2").astype(float)


mic, ref, clean = load(".mic.raw"), load(".ref.raw"), load(".clean.raw")
try:
    aec = load(".aec.raw")  # the canceller's own output, before the preprocessor (newer recordings)
except IOError:
    aec = None
n = min(len(mic), len(ref), len(clean), len(aec) if aec is not None else len(mic))
mic, ref, clean = mic[:n], ref[:n], clean[:n]
if aec is not None:
    aec = aec[:n]
# The preprocessor hands back each frame one 10 ms frame late: line it up with the mic.
clean = np.concatenate([clean[rate // 100:], np.zeros(rate // 100)])


def db(x):
    return 10 * np.log10(np.mean(x**2) + 1e-9)


# Where does the echo sit relative to the reference? It should come after it, by about the 30 ms
# lead, and stay well inside the canceller's 150 ms filter. Loudness envelopes (10 ms) survive the
# phase changes of LG's sound processing and the mic, so they find it even when the waveforms don't match.
def envelope(x):
    k = len(x) // (rate // 100)
    e = np.log(np.sqrt((x[:k * (rate // 100)].reshape(k, -1) ** 2).mean(1)) + 1.0)
    return e


env_mic, env_ref = envelope(mic), envelope(ref)
step = 400  # 4 s windows
for start in range(0, len(env_ref) - step + 1, step):
    r = env_ref[start:start + step]
    if np.ptp(r) < 1.0:
        continue  # no speech from the TV here
    best = None
    for lag in range(-10, 26):  # -100 .. +250 ms
        lo, hi = max(0, start + lag), min(len(env_mic), start + step + lag)
        m = env_mic[lo:hi]
        rr = r[lo - (start + lag):len(m) + lo - (start + lag)]
        c = np.corrcoef(m, rr)[0, 1]
        if best is None or c > best[1]:
            best = (lag * 10, c)
    print("echo after reference (envelopes): %+4d ms (correlation %.2f) at %.0f s" % (best[0], best[1], start / 100.0))

window = 6 * rate
best = None
for start in range(0, n - window, window):
    r, m = ref[start:start + window], mic[start:start + window]
    if db(r) < 40:
        continue
    corr = np.fft.irfft(np.fft.rfft(m, 2 * window) * np.conj(np.fft.rfft(r, 2 * window)))
    lags = np.concatenate([corr[-rate // 2:], corr[:rate // 2]])
    lag = int(np.argmax(np.abs(lags))) - rate // 2
    peak = np.max(np.abs(lags)) / (np.linalg.norm(r) * np.linalg.norm(m) + 1e-9)
    print("echo lag vs reference: %+.1f ms (correlation %.2f) at %.1f s" % (lag * 1000.0 / rate, peak, start / rate))

frame = rate // 10  # 100 ms blocks
rows = []
for i in range(0, n - frame, frame):
    rows.append((i / rate, db(ref[i:i + frame]), db(mic[i:i + frame]), db(clean[i:i + frame]),
                 db(aec[i:i + frame]) if aec is not None else np.nan))
rows = np.array(rows)
playing = rows[:, 1] > 45  # reference has audio
quiet = rows[:, 1] < 20
print("blocks with TV speech: %d, quiet: %d" % (playing.sum(), quiet.sum()))
if playing.any():
    if aec is not None:
        reduction = rows[playing, 2] - rows[playing, 4]
        print("removed by the canceller alone while the TV talks: median %.1f dB, p10 %.1f dB, p90 %.1f dB"
              % (np.median(reduction), np.percentile(reduction, 10), np.percentile(reduction, 90)))
    reduction = rows[playing, 2] - rows[playing, 3]
    print("removed with the preprocessor too: median %.1f dB, p10 %.1f dB, p90 %.1f dB"
          % (np.median(reduction), np.percentile(reduction, 10), np.percentile(reduction, 90)))
    print("mic level while the TV talks: median %.1f dB (raw) -> %.1f dB (clean)"
          % (np.median(rows[playing, 2]), np.median(rows[playing, 3])))
if quiet.any():
    print("room level when the TV is quiet: %.1f dB raw, %.1f dB clean" % (np.median(rows[quiet, 2]), np.median(rows[quiet, 3])))
print("\n time   ref   mic    aec  clean  (dB, 16-bit full scale = 90 dB)")
for t, r, m, c, a in rows[::5]:
    print("%5.1f %5.0f %5.0f %6.0f %5.0f" % (t, r, m, a, c))
