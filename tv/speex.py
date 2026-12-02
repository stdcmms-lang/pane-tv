# ctypes bindings for the TV's libspeexdsp: echo canceller plus the
# preprocessor that removes residual echo and noise.

import ctypes

_lib = ctypes.CDLL("libspeexdsp.so.1")
_lib.speex_echo_state_init.restype = ctypes.c_void_p
_lib.speex_echo_state_init.argtypes = [ctypes.c_int, ctypes.c_int]
_lib.speex_echo_cancellation.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p]
_lib.speex_echo_cancellation.restype = None
_lib.speex_echo_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
_lib.speex_echo_state_reset.argtypes = [ctypes.c_void_p]
_lib.speex_echo_state_destroy.argtypes = [ctypes.c_void_p]
_lib.speex_preprocess_state_init.restype = ctypes.c_void_p
_lib.speex_preprocess_state_init.argtypes = [ctypes.c_int, ctypes.c_int]
_lib.speex_preprocess_run.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_lib.speex_preprocess_run.restype = ctypes.c_int
_lib.speex_preprocess_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
_lib.speex_preprocess_state_destroy.argtypes = [ctypes.c_void_p]

SPEEX_ECHO_SET_SAMPLING_RATE = 24
SPEEX_PREPROCESS_SET_DENOISE = 0
SPEEX_PREPROCESS_SET_AGC = 2
SPEEX_PREPROCESS_SET_DEREVERB = 8
SPEEX_PREPROCESS_SET_NOISE_SUPPRESS = 18
SPEEX_PREPROCESS_SET_ECHO_SUPPRESS = 20
SPEEX_PREPROCESS_SET_ECHO_SUPPRESS_ACTIVE = 22
SPEEX_PREPROCESS_SET_ECHO_STATE = 24


def _int(value):
    return ctypes.byref(ctypes.c_int(value))


class EchoCanceller(object):
    """Removes the TV's own playback from microphone frames.

    process(mic, reference) takes one frame of each (s16le bytes, same length)
    and returns the cleaned frame.
    The reference must be the audio that produced the echo in this mic frame,
    give or take the filter length.
    """

    def __init__(self, rate, frame, tail_ms, noise_suppress_db=-15, echo_suppress_db=-40, echo_suppress_active_db=-15,
                 keep_aec_output=False):
        self.frame = frame
        self.keep_aec_output = keep_aec_output  # for measurements: the canceller's own output, before the preprocessor
        self.aec_output = b""
        self._echo = _lib.speex_echo_state_init(frame, rate * tail_ms // 1000)
        _lib.speex_echo_ctl(self._echo, SPEEX_ECHO_SET_SAMPLING_RATE, _int(rate))
        self._pre = _lib.speex_preprocess_state_init(frame, rate)
        # The preprocessor only applies echo suppression when denoising is on.
        _lib.speex_preprocess_ctl(self._pre, SPEEX_PREPROCESS_SET_DENOISE, _int(1))
        _lib.speex_preprocess_ctl(self._pre, SPEEX_PREPROCESS_SET_NOISE_SUPPRESS, _int(noise_suppress_db))
        _lib.speex_preprocess_ctl(self._pre, SPEEX_PREPROCESS_SET_AGC, _int(0))
        _lib.speex_preprocess_ctl(self._pre, SPEEX_PREPROCESS_SET_DEREVERB, _int(0))
        # Speex's own VAD is a placeholder in this version (it says so), so it stays at its default, off.
        _lib.speex_preprocess_ctl(self._pre, SPEEX_PREPROCESS_SET_ECHO_SUPPRESS, _int(echo_suppress_db))
        _lib.speex_preprocess_ctl(self._pre, SPEEX_PREPROCESS_SET_ECHO_SUPPRESS_ACTIVE, _int(echo_suppress_active_db))
        _lib.speex_preprocess_ctl(self._pre, SPEEX_PREPROCESS_SET_ECHO_STATE, ctypes.c_void_p(self._echo))
        self._out = ctypes.create_string_buffer(frame * 2)

    def process(self, mic, reference):
        _lib.speex_echo_cancellation(self._echo, mic, reference, self._out)
        if self.keep_aec_output:
            self.aec_output = self._out.raw
        _lib.speex_preprocess_run(self._pre, self._out)
        return self._out.raw

    def reset(self):
        _lib.speex_echo_state_reset(self._echo)

    def close(self):
        if self._pre:
            _lib.speex_preprocess_state_destroy(self._pre)
            self._pre = None
        if self._echo:
            _lib.speex_echo_state_destroy(self._echo)
            self._echo = None
