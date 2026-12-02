# Minimal V4L2 webcam capture through ctypes (the TV's Python 2.7 has no mmap
# module, and its fcntl.ioctl can't take V4L2's large request numbers).
# Structures follow linux/videodev2.h for 32-bit ARM.

from __future__ import division

import ctypes
import ctypes.util
import os
import select

_libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
_libc.ioctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p]
_libc.mmap.restype = ctypes.c_void_p
_libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
_libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]

BUF_TYPE_VIDEO_CAPTURE = 1
MEMORY_MMAP = 1
FRMSIZE_TYPE_DISCRETE = 1


def fourcc(code):
    return ord(code[0]) | ord(code[1]) << 8 | ord(code[2]) << 16 | ord(code[3]) << 24


def fourcc_name(value):
    return "".join(chr((value >> s) & 0xFF) for s in (0, 8, 16, 24))


class Capability(ctypes.Structure):
    _fields_ = [("driver", ctypes.c_char * 16), ("card", ctypes.c_char * 32), ("bus_info", ctypes.c_char * 32),
                ("version", ctypes.c_uint32), ("capabilities", ctypes.c_uint32), ("device_caps", ctypes.c_uint32),
                ("reserved", ctypes.c_uint32 * 3)]


class FmtDesc(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint32), ("type", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("description", ctypes.c_char * 32), ("pixelformat", ctypes.c_uint32), ("reserved", ctypes.c_uint32 * 4)]


class PixFormat(ctypes.Structure):
    _fields_ = [("width", ctypes.c_uint32), ("height", ctypes.c_uint32), ("pixelformat", ctypes.c_uint32),
                ("field", ctypes.c_uint32), ("bytesperline", ctypes.c_uint32), ("sizeimage", ctypes.c_uint32),
                ("colorspace", ctypes.c_uint32), ("priv", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                ("ycbcr_enc", ctypes.c_uint32), ("quantization", ctypes.c_uint32), ("xfer_func", ctypes.c_uint32)]


class Format(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("pix", PixFormat), ("_pad", ctypes.c_uint8 * (200 - ctypes.sizeof(PixFormat)))]


class Fract(ctypes.Structure):
    _fields_ = [("numerator", ctypes.c_uint32), ("denominator", ctypes.c_uint32)]


class CaptureParm(ctypes.Structure):
    _fields_ = [("capability", ctypes.c_uint32), ("capturemode", ctypes.c_uint32), ("timeperframe", Fract),
                ("extendedmode", ctypes.c_uint32), ("readbuffers", ctypes.c_uint32), ("reserved", ctypes.c_uint32 * 4)]


class StreamParm(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("capture", CaptureParm),
                ("_pad", ctypes.c_uint8 * (200 - ctypes.sizeof(CaptureParm)))]


class FrmSizeEnum(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint32), ("pixel_format", ctypes.c_uint32), ("type", ctypes.c_uint32),
                ("width", ctypes.c_uint32), ("height", ctypes.c_uint32), ("_stepwise", ctypes.c_uint32 * 4),
                ("reserved", ctypes.c_uint32 * 2)]


class FrmIvalEnum(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint32), ("pixel_format", ctypes.c_uint32), ("width", ctypes.c_uint32),
                ("height", ctypes.c_uint32), ("type", ctypes.c_uint32), ("discrete", Fract),
                ("_stepwise", ctypes.c_uint32 * 4), ("reserved", ctypes.c_uint32 * 2)]


class QueryCtrl(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint32), ("type", ctypes.c_uint32), ("name", ctypes.c_char * 32),
                ("minimum", ctypes.c_int32), ("maximum", ctypes.c_int32), ("step", ctypes.c_int32),
                ("default_value", ctypes.c_int32), ("flags", ctypes.c_uint32), ("reserved", ctypes.c_uint32 * 2)]


class Control(ctypes.Structure):
    _fields_ = [("id", ctypes.c_uint32), ("value", ctypes.c_int32)]


class RequestBuffers(ctypes.Structure):
    _fields_ = [("count", ctypes.c_uint32), ("type", ctypes.c_uint32), ("memory", ctypes.c_uint32),
                ("reserved", ctypes.c_uint32 * 2)]


class Timecode(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("frames", ctypes.c_uint8),
                ("seconds", ctypes.c_uint8), ("minutes", ctypes.c_uint8), ("hours", ctypes.c_uint8),
                ("userbits", ctypes.c_uint8 * 4)]


class Buffer(ctypes.Structure):
    _fields_ = [("index", ctypes.c_uint32), ("type", ctypes.c_uint32), ("bytesused", ctypes.c_uint32),
                ("flags", ctypes.c_uint32), ("field", ctypes.c_uint32), ("tv_sec", ctypes.c_long),
                ("tv_usec", ctypes.c_long), ("timecode", Timecode), ("sequence", ctypes.c_uint32),
                ("memory", ctypes.c_uint32), ("offset", ctypes.c_uint32), ("length", ctypes.c_uint32),
                ("reserved2", ctypes.c_uint32), ("reserved", ctypes.c_uint32)]


def _ioc(direction, number, struct):
    return (direction << 30) | (ctypes.sizeof(struct) << 16) | (ord("V") << 8) | number


QUERYCAP = _ioc(2, 0, Capability)
ENUM_FMT = _ioc(3, 2, FmtDesc)
S_FMT = _ioc(3, 5, Format)
REQBUFS = _ioc(3, 8, RequestBuffers)
QUERYBUF = _ioc(3, 9, Buffer)
QBUF = _ioc(3, 15, Buffer)
DQBUF = _ioc(3, 17, Buffer)
STREAMON = _ioc(1, 18, ctypes.c_int)
STREAMOFF = _ioc(1, 19, ctypes.c_int)
S_PARM = _ioc(3, 22, StreamParm)
ENUM_FRAMESIZES = _ioc(3, 74, FrmSizeEnum)
QUERYCTRL = _ioc(3, 36, QueryCtrl)
G_CTRL = _ioc(3, 27, Control)
S_CTRL = _ioc(3, 28, Control)
CTRL_FLAG_NEXT_CTRL = 0x80000000
CTRL_FLAG_DISABLED = 0x0001
ENUM_FRAMEINTERVALS = _ioc(3, 75, FrmIvalEnum)


class V4L2Error(Exception):
    pass


def find_webcam():
    """Path to a device node for the USB webcam.

    The TV's /dev is a fixed list that doesn't match its hardware (/dev/video0
    is one of LG's internal devices), so this finds the uvcvideo device in
    sysfs and makes a node for it in /tmp."""
    base = "/sys/class/video4linux"
    for name in sorted(os.listdir(base)):
        driver = os.path.join(base, name, "device", "driver")
        if os.path.islink(driver) and os.path.basename(os.readlink(driver)) == "uvcvideo":
            major, minor = [int(x) for x in open(os.path.join(base, name, "dev")).read().split(":")]
            path = "/tmp/webcam-%d-%d" % (major, minor)
            if not os.path.exists(path):
                os.mknod(path, 0o600 | 0o020000, os.makedev(major, minor))  # character device
            return path
    raise V4L2Error("no USB webcam found")


class Camera(object):
    def __init__(self, path=None):
        self.fd = os.open(path or find_webcam(), os.O_RDWR | os.O_NONBLOCK)
        self.buffers = []
        self.streaming = False

    def ioctl(self, request, struct, ok_errnos=()):
        if _libc.ioctl(self.fd, request, ctypes.byref(struct)) < 0:
            errno = ctypes.get_errno()
            if errno in ok_errnos:
                return False
            raise V4L2Error("ioctl %#x: %s" % (request, os.strerror(errno)))
        return True

    def capability(self):
        cap = Capability()
        self.ioctl(QUERYCAP, cap)
        return cap

    def formats(self):
        """[(fourcc, description, [(width, height, [fps, ...]), ...]), ...]"""
        out = []
        index = 0
        while True:
            desc = FmtDesc(index=index, type=BUF_TYPE_VIDEO_CAPTURE)
            if not self.ioctl(ENUM_FMT, desc, ok_errnos=(22,)):
                break
            sizes = []
            size_index = 0
            while True:
                size = FrmSizeEnum(index=size_index, pixel_format=desc.pixelformat)
                if not self.ioctl(ENUM_FRAMESIZES, size, ok_errnos=(22,)) or size.type != FRMSIZE_TYPE_DISCRETE:
                    break
                rates = []
                rate_index = 0
                while True:
                    ival = FrmIvalEnum(index=rate_index, pixel_format=desc.pixelformat, width=size.width, height=size.height)
                    if not self.ioctl(ENUM_FRAMEINTERVALS, ival, ok_errnos=(22,)) or not ival.discrete.numerator:
                        break
                    rates.append(round(ival.discrete.denominator / ival.discrete.numerator, 1))
                    rate_index += 1
                sizes.append((size.width, size.height, rates))
                size_index += 1
            out.append((fourcc_name(desc.pixelformat), desc.description, sizes))
            index += 1
        return out

    def controls(self):
        """[(id, name, minimum, maximum, step, default, current), ...] for every control the camera has."""
        out = []
        query = QueryCtrl(id=CTRL_FLAG_NEXT_CTRL)
        while self.ioctl(QUERYCTRL, query, ok_errnos=(22,)):
            if not query.flags & CTRL_FLAG_DISABLED and query.type != 6:  # 6 = control class heading
                value = Control(id=query.id)
                current = value.value if self.ioctl(G_CTRL, value, ok_errnos=(13, 22, 5)) else None
                out.append((query.id, query.name, query.minimum, query.maximum, query.step, query.default_value, current))
            query = QueryCtrl(id=query.id | CTRL_FLAG_NEXT_CTRL)
        return out

    def set_control(self, control_id, value):
        self.ioctl(S_CTRL, Control(id=control_id, value=value))

    def start(self, width, height, pixel_format="MJPG", fps=30, count=4):
        fmt = Format(type=BUF_TYPE_VIDEO_CAPTURE)
        fmt.pix.width, fmt.pix.height, fmt.pix.pixelformat = width, height, fourcc(pixel_format)
        self.ioctl(S_FMT, fmt)
        self.width, self.height, self.pixel_format = fmt.pix.width, fmt.pix.height, fourcc_name(fmt.pix.pixelformat)
        parm = StreamParm(type=BUF_TYPE_VIDEO_CAPTURE)
        parm.capture.timeperframe.numerator, parm.capture.timeperframe.denominator = 1, fps
        self.ioctl(S_PARM, parm)
        self.fps = parm.capture.timeperframe.denominator / max(parm.capture.timeperframe.numerator, 1)
        req = RequestBuffers(count=count, type=BUF_TYPE_VIDEO_CAPTURE, memory=MEMORY_MMAP)
        self.ioctl(REQBUFS, req)
        for i in range(req.count):
            buf = Buffer(index=i, type=BUF_TYPE_VIDEO_CAPTURE, memory=MEMORY_MMAP)
            self.ioctl(QUERYBUF, buf)
            address = _libc.mmap(None, buf.length, 3, 1, self.fd, buf.offset)  # PROT_READ|WRITE, MAP_SHARED
            if address in (None, ctypes.c_void_p(-1).value):
                raise V4L2Error("mmap failed")
            self.buffers.append((address, buf.length))
            self.ioctl(QBUF, buf)
        kind = ctypes.c_int(BUF_TYPE_VIDEO_CAPTURE)
        self.ioctl(STREAMON, kind)
        self.streaming = True

    def read(self, timeout=1.0):
        """Waits for the next frame: (bytes, driver timestamp in seconds, sequence)."""
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            raise V4L2Error("no frame within %.1f s" % timeout)
        buf = Buffer(type=BUF_TYPE_VIDEO_CAPTURE, memory=MEMORY_MMAP)
        self.ioctl(DQBUF, buf)
        address, _ = self.buffers[buf.index]
        data = ctypes.string_at(address, buf.bytesused)
        self.ioctl(QBUF, buf)
        return data, buf.tv_sec + buf.tv_usec / 1e6, buf.sequence

    def close(self):
        if self.streaming:
            self.ioctl(STREAMOFF, ctypes.c_int(BUF_TYPE_VIDEO_CAPTURE))
            self.streaming = False
        for address, length in self.buffers:
            _libc.munmap(address, length)
        self.buffers = []
        os.close(self.fd)
