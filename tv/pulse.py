# Minimal ctypes bindings for the TV's libpulse-simple and a monotonic clock.
# Python 2.7 (the TV's only Python); nothing to install.

import ctypes
import ctypes.util

PA_STREAM_PLAYBACK = 1
PA_STREAM_RECORD = 2
PA_SAMPLE_S16LE = 3
DEFAULT = 0xFFFFFFFF  # (uint32_t) -1: let PulseAudio choose


class SampleSpec(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]


class BufferAttr(ctypes.Structure):
    _fields_ = [
        ("maxlength", ctypes.c_uint32),
        ("tlength", ctypes.c_uint32),
        ("prebuf", ctypes.c_uint32),
        ("minreq", ctypes.c_uint32),
        ("fragsize", ctypes.c_uint32),
    ]


_lib = ctypes.CDLL("libpulse-simple.so.0")
_lib.pa_simple_new.restype = ctypes.c_void_p
_lib.pa_simple_new.argtypes = [
    ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p,
    ctypes.POINTER(SampleSpec), ctypes.c_void_p, ctypes.POINTER(BufferAttr), ctypes.POINTER(ctypes.c_int),
]
for _name in ("pa_simple_read", "pa_simple_write"):
    getattr(_lib, _name).argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int)]
    getattr(_lib, _name).restype = ctypes.c_int
for _name in ("pa_simple_flush", "pa_simple_drain"):
    getattr(_lib, _name).argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    getattr(_lib, _name).restype = ctypes.c_int
_lib.pa_simple_get_latency.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
_lib.pa_simple_get_latency.restype = ctypes.c_uint64
_lib.pa_simple_free.argtypes = [ctypes.c_void_p]
_lib.pa_simple_free.restype = None

_pulse = ctypes.CDLL("libpulse.so.0")
_pulse.pa_strerror.restype = ctypes.c_char_p
_pulse.pa_strerror.argtypes = [ctypes.c_int]


class PulseError(Exception):
    pass


def _check(result, error):
    if result < 0:
        raise PulseError(_pulse.pa_strerror(error.value))


class Stream(object):
    """A blocking PulseAudio stream of mono or stereo s16le audio.

    Reads block until a full buffer has been recorded; writes block while the
    server's buffer is full, so a playback loop is paced by the sound card.
    """

    def __init__(self, direction, device, name, rate, channels=1, latency_ms=None, fragment_ms=10):
        bytes_per_ms = rate * channels * 2 // 1000
        attr = BufferAttr(DEFAULT, DEFAULT, DEFAULT, DEFAULT, DEFAULT)
        if direction == PA_STREAM_PLAYBACK and latency_ms:
            attr.tlength = latency_ms * bytes_per_ms
            attr.minreq = fragment_ms * bytes_per_ms
            attr.prebuf = attr.minreq
        if direction == PA_STREAM_RECORD:
            attr.fragsize = fragment_ms * bytes_per_ms
        spec = SampleSpec(PA_SAMPLE_S16LE, rate, channels)
        error = ctypes.c_int(0)
        self._handle = _lib.pa_simple_new(
            None, b"pane-tv", direction, device, name, ctypes.byref(spec), None, ctypes.byref(attr), ctypes.byref(error)
        )
        if not self._handle:
            raise PulseError("%s: %s" % (device, _pulse.pa_strerror(error.value)))
        self.rate = rate
        self.channels = channels

    def read(self, nbytes):
        buf = ctypes.create_string_buffer(nbytes)
        error = ctypes.c_int(0)
        _check(_lib.pa_simple_read(self._handle, buf, nbytes, ctypes.byref(error)), error)
        return buf.raw

    def write(self, data):
        error = ctypes.c_int(0)
        _check(_lib.pa_simple_write(self._handle, data, len(data), ctypes.byref(error)), error)

    def latency_us(self):
        """Playback: how long until the next written sample is heard. Record: how much is buffered."""
        error = ctypes.c_int(0)
        value = _lib.pa_simple_get_latency(self._handle, ctypes.byref(error))
        if value == 0xFFFFFFFFFFFFFFFF:
            raise PulseError(_pulse.pa_strerror(error.value))
        return value

    def flush(self):
        error = ctypes.c_int(0)
        _check(_lib.pa_simple_flush(self._handle, ctypes.byref(error)), error)

    def close(self):
        if self._handle:
            _lib.pa_simple_free(self._handle)
            self._handle = None


class _Timespec(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_nsec", ctypes.c_long)]


_libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
_libc.clock_gettime.argtypes = [ctypes.c_int, ctypes.POINTER(_Timespec)]
CLOCK_MONOTONIC = 1


def now_ms():
    """Monotonic milliseconds (Python 2 has no time.monotonic)."""
    ts = _Timespec()
    _libc.clock_gettime(CLOCK_MONOTONIC, ctypes.byref(ts))
    return ts.tv_sec * 1000.0 + ts.tv_nsec / 1e6
