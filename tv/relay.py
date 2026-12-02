# Bridges facetrack, the phone tracker and the voice assistant to the TV app (app/). Runs on the TV as root (Python 2.7).
#
# One WebSocket browser at 127.0.0.1:5006; explicitly selected webcam/phone source.
# Webcam/voice UDP remain loopback-only; phone UDP is 0.0.0.0:5008 while the app
# is connected. Nonblocking bounded output and background process lifecycle keep
# pose delivery responsive. The TV lacks BaseHTTPServer/logging/mmap.
# Usage: python2.7 relay.py

from __future__ import print_function

import base64
import hashlib
import json
import math
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import time
import threading
import errno

HERE = os.path.dirname(os.path.abspath(__file__))
WS_PORT = 5006
TRACK_PORT = 5005
PHONE_PORT = 5008
MAX_PHONE = 1199
PREVIEW = "/tmp/facetrack-preview.gray"
# Extra facetrack options per camera, keyed by the camera's USB name ("default" for any other),
# e.g. {"Arducam OV9281 USB Camera": "--size 1280x800 --half --rotate 180"}.
ARGS_FILE = os.path.join(HERE, "cameras.json")
# Geometry for the app (camera field of view and position, prediction...), sent when it connects.
SETTINGS_FILE = os.path.join(HERE, "window.json")
# The voice assistant (live.py, next to this file): the app starts and stops conversations through us, and it
# sends its voice levels here so the orb's halo follows the AI's speech.
VOICE = ["python2.7", "-u", os.path.join(HERE, "live.py")]
LEVELS_PORT = 5007
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def log(message):
    print("%s relay: %s" % (time.strftime("%H:%M:%S"), message))
    sys.stdout.flush()


def handshake(conn):
    conn.settimeout(3)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            return False
        data += chunk
        if len(data) > 16384:
            return False
    headers = {}
    for line in data.decode("latin-1").split("\r\n")[1:]:
        if ": " in line:
            key, value = line.split(": ", 1)
            headers[key.lower()] = value.strip()
    key = headers.get("sec-websocket-key")
    if not key:
        conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
        return False
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode())
    return True


def frame(payload, binary=False):
    opcode = 0x2 if binary else 0x1
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return head + payload


class ClientReader(object):
    """Reads (masked) frames from the browser; we only expect short text commands and close."""

    def __init__(self, conn):
        self.conn = conn
        self.buf = b""

    def messages(self):
        chunk = self.conn.recv(65536)
        if not chunk:
            raise EOFError
        self.buf += chunk
        if len(self.buf) > 131072:
            raise EOFError("oversized client buffer")
        out = []
        while len(self.buf) >= 2:
            b0, b1 = struct.unpack("!BB", self.buf[:2])
            n, pos = b1 & 0x7F, 2
            if n == 126:
                if len(self.buf) < 4:
                    break
                n, pos = struct.unpack("!H", self.buf[2:4])[0], 4
            elif n == 127:
                if len(self.buf) < 10:
                    break
                n, pos = struct.unpack("!Q", self.buf[2:10])[0], 10
            if n > 65536:
                raise EOFError("oversized client frame")
            masked = b1 & 0x80
            if len(self.buf) < pos + (4 if masked else 0) + n:
                break
            mask = self.buf[pos:pos + 4] if masked else b"\0\0\0\0"
            pos += 4 if masked else 0
            data = bytearray(self.buf[pos:pos + n])
            for i in range(n):
                data[i] ^= ord(mask[i % 4:i % 4 + 1])
            self.buf = self.buf[pos + n:]
            opcode = b0 & 0x0F
            if opcode == 0x8:
                raise EOFError
            if opcode == 0x1:
                out.append(bytes(data).decode("utf-8", "replace"))
        return out


def camera_name():
    base = "/sys/class/video4linux"
    for name in sorted(os.listdir(base)):
        driver = os.path.join(base, name, "device", "driver")
        if os.path.islink(driver) and os.readlink(driver).endswith("uvcvideo"):
            return open(os.path.join(base, name, "name")).read().strip()
    return None


def start_tracker():
    try:
        options = json.load(open(ARGS_FILE)) if os.path.exists(ARGS_FILE) else {}
    except ValueError as error:
        log("ignoring %s: %s" % (ARGS_FILE, error))
        options = {}
    camera = camera_name()
    extra = options.get(camera, options.get("default", "")).split()
    log("camera: %s, options: %s" % (camera, " ".join(extra) or "none"))
    return subprocess.Popen([os.path.join(HERE, "facetrack"), "--port", str(TRACK_PORT), "--preview", PREVIEW] + extra,
                            stderr=open("/tmp/facetrack.log", "w"))


def stop_tracker(tracker):
    if tracker and tracker.poll() is None:
        tracker.terminate()
        tracker.wait()


def last_line(path):
    try:
        lines = open(path).read().strip().splitlines()
        return lines[-1] if lines else ""
    except IOError:
        return ""


def log_stats(packets):
    """One line per 5 s: update rate, timings, and how much the eye position wobbles."""
    span = (packets[-1]["sentMs"] - packets[0]["sentMs"]) / 1000.0 or 1.0
    found = [p for p in packets if p.get("found")]

    def mean(values):
        return sum(values) / float(len(values)) if values else float("nan")

    def spread(values):
        m = mean(values)
        return math.sqrt(mean([(v - m) ** 2 for v in values])) if len(values) > 1 else float("nan")

    log("%.1f updates/s, face in %d/%d, detect %.0f ms, decode %.0f ms, frame age %.0f ms | "
        "eye x %.1f px (sd %.2f), y %.1f px (sd %.2f), eye spacing %.1f px (sd %.2f), frame %sx%s" % (
            len(packets) / span, len(found), len(packets), mean([p["detectMs"] for p in packets]),
            mean([p.get("decodeMs", 0) for p in packets]), mean([p["sentMs"] - p["capturedMs"] for p in packets]),
            mean([p["eyeX"] for p in found]), spread([p["eyeX"] for p in found]),
            mean([p["eyeY"] for p in found]), spread([p["eyeY"] for p in found]),
            mean([p["eyeDist"] for p in found]), spread([p["eyeDist"] for p in found]),
            packets[-1].get("width"), packets[-1].get("height")))


class Voice(object):
    """One conversation with the voice assistant at a time."""

    def __init__(self):
        self.process = None

    def running(self):
        return self.process is not None and self.process.poll() is None

    def start(self):
        if not self.running():
            log("conversation starting")
            self.process = subprocess.Popen(VOICE, cwd=os.path.dirname(VOICE[2]),
                                            stdout=open("/tmp/voice.log", "w"), stderr=subprocess.STDOUT)

    def stop(self, wait=0):
        """Asks it to end gracefully (it closes the session and reports usage)."""
        if self.running():
            log("conversation ending")
            self.process.send_signal(signal.SIGINT)
            deadline = time.time() + wait
            while wait and self.process.poll() is None and time.time() < deadline:
                time.sleep(0.1)
            if self.process.poll() is None and wait:
                self.process.kill()


# Keep validation independent of webcam parsing. Python 2.7 has no math.isfinite.
try:
    string_types = (basestring,)
    integer_types = (int, long)
except NameError:
    string_types = (str,)
    integer_types = (int,)


def number(v, limit=1e12):
    return isinstance(v, (float,) + integer_types) and not isinstance(v, bool) and not math.isnan(v) and not math.isinf(v) and abs(v) <= limit


def integer(v):
    return isinstance(v, integer_types) and not isinstance(v, bool) and 0 <= v <= 9007199254740991


def short_text(v, limit=100):
    return isinstance(v, string_types) and 0 < len(v) <= limit


def reject_constant(value):
    raise ValueError("nonfinite JSON number")


def phone_packet(data):
    if len(data) > MAX_PHONE:
        return None
    try:
        p = json.loads(data, parse_constant=reject_constant)
        if not isinstance(p, dict) or (not integer(p.get("v")) or p["v"] != 1) or not short_text(p.get("session"), 64):
            return None
        json.dumps(p, allow_nan=False)  # reject nonfinite values even in unknown extension fields
        kind = p.get("type")
        if kind in ("phone_pose", "phone_status"):
            if not all(integer(p.get(k)) for k in ("seq", "revision")):
                return None
            if not all(number(p.get(k)) and p[k] >= 0 for k in ("captureTime", "sendTime")):
                return None
            if p["sendTime"] < p["captureTime"] or p["sendTime"] - p["captureTime"] > 30:
                return None
            if p.get("tracking") not in ("normal", "limited", "unavailable") or not short_text(p.get("reason")):
                return None
            if p.get("calibration") not in ("invalid", "collecting", "verifying", "valid") or not isinstance(p.get("markerVisible"), bool):
                return None
            if kind == "phone_pose":
                if p["tracking"] != "normal" or p["calibration"] != "valid":
                    return None
                for key, limit in (("eye", 20), ("velocity", 20)):
                    v = p.get(key)
                    if not isinstance(v, list) or len(v) != 3 or not all(number(x, limit) for x in v):
                        return None
                if not 0.1 <= p["eye"][2] <= 20:
                    return None
            elif "eye" in p or "velocity" in p:
                return None
        elif kind == "phone_pong":
            if not short_text(p.get("id"), 64) or not all(number(p.get(k)) and p[k] >= 0 for k in ("b1", "p2", "p3")) or p["p3"] < p["p2"]:
                return None
        elif kind == "calibration_request":
            if p.get("action") not in ("show", "hide") or not short_text(p.get("requestID"), 64) or not integer(p.get("controlSeq")) or not integer(p.get("revision")):
                return None
        else:
            return None
        return p
    except (ValueError, TypeError, OverflowError, RuntimeError):
        return None


class Output(object):
    """Nonblocking bounded WS queue. Never replace the partially written frame.
    Coalesce unsent poses/previews/levels; disconnect rather than backlog controls.
    """
    def __init__(self):
        self.pending = []
        self.active = b""

    def put(self, p, key=None, binary=False):
        payload = p if binary else json.dumps(p, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if key:
            self.pending = [(k, v) for k, v in self.pending if k != key]
        self.pending.append((key, frame(payload, binary)))
        if len(self.pending) > 128 or sum(len(v) for _, v in self.pending) > 262144:
            raise EOFError("slow browser: output limit")

    def flush(self, conn):
        if not self.active and self.pending:
            self.active = self.pending.pop(0)[1]
        if self.active:
            try:
                n = conn.send(self.active)
                if not n:
                    raise EOFError
                self.active = self.active[n:]
            except socket.error as error:
                if error.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                    raise


class Processes(threading.Thread):
    """Process startup/termination and preview disk IO never block pose delivery."""
    def __init__(self):
        threading.Thread.__init__(self)
        self.daemon = True
        self.source = None  # wait for explicit browser ownership
        self.camera = False
        self.done = False
        self.commands = []
        self.events = []
        self.lock = threading.Lock()

    def event(self, p, key=None, binary=False):
        with self.lock:
            if key:
                self.events = [e for e in self.events if e[1] != key]
            self.events.append((p, key, binary))

    def take(self):
        with self.lock:
            out, self.events = self.events, []
        return out

    def command(self, value):
        with self.lock:
            self.commands.append(value)

    def run(self):
        tracker, retry, preview_at, last_preview = None, 0, 0, 0
        voice, was_on = Voice(), False
        try:
            while not self.done:
                if self.source != "webcam" and tracker:
                    stop_tracker(tracker)
                    tracker = None
                if self.source == "webcam":
                    if tracker and tracker.poll() is not None:
                        reason = last_line("/tmp/facetrack.log") or "exited"
                        self.event({"type": "error", "error": reason[:300]})
                        tracker, retry = None, time.time() + 2
                    if tracker is None and time.time() >= retry:
                        try:
                            tracker = start_tracker()
                        except (OSError, IOError) as error:
                            self.event({"type": "error", "error": str(error)})
                            retry = time.time() + 2
                with self.lock:
                    commands, self.commands = self.commands, []
                for command in commands:
                    try:
                        if command == "voice start":
                            voice.start()
                        elif command == "voice stop":
                            voice.stop()
                    except OSError as error:
                        self.event({"type": "error", "error": str(error)})
                if voice.running() != was_on:
                    was_on = voice.running()
                    self.event({"type": "voice", "voice": "on" if was_on else "off"})
                    if not was_on:
                        log("conversation ended: %s" % last_line("/tmp/voice.log"))
                if self.source == "webcam" and self.camera and time.time() - preview_at > 0.08:
                    preview_at = time.time()
                    try:
                        mtime = os.stat(PREVIEW).st_mtime
                        if mtime != last_preview:
                            last_preview = mtime
                            with open(PREVIEW, "rb") as f:
                                self.event(b"camera_preview\n" + f.read(100000), "preview", True)
                    except (OSError, IOError):
                        pass
                time.sleep(0.02)
        finally:
            stop_tracker(tracker)
            voice.stop(wait=10)


def serve(conn):
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", TRACK_PORT))
    levels = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    levels.bind(("127.0.0.1", LEVELS_PORT))
    phone = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    phone.bind(("0.0.0.0", PHONE_PORT))
    for s in (conn, udp, levels, phone):
        s.setblocking(False)
    worker, output = Processes(), Output()
    worker.start()
    reader = ClientReader(conn)
    settings = {}
    if os.path.exists(SETTINGS_FILE):
        try:
            settings = json.load(open(SETTINGS_FILE))
        except ValueError as error:
            log("ignoring %s: %s" % (SETTINGS_FILE, error))
    output.put({"type": "settings", "settings": settings})
    source, phone_addr, phone_seen, phone_session, phone_seq = None, None, 0, None, -1
    retired = []
    calib_key, calib_logged = None, 0  # last calibration step/reason logged
    sent, stats = 0, []
    try:
        while True:
            for p, key, binary in worker.take():
                output.put(p, key, binary)
            readable, writable, _ = select.select([udp, conn, levels, phone], [conn] if output.active or output.pending else [], [], 0.02)
            if conn in writable:
                output.flush(conn)
            if conn in readable:
                for message in reader.messages():
                    if message in ("camera on", "camera off"):
                        worker.camera = message == "camera on"
                    elif message.startswith("stats "):
                        log("app " + message[6:2000])
                    elif message in ("voice start", "voice stop"):
                        worker.command(message)
                    else:
                        try:
                            p = json.loads(message)
                            if not isinstance(p, dict):
                                continue
                            if p.get("type") == "source" and p.get("source") in ("phone", "webcam"):
                                source = worker.source = p["source"]
                                stats = []
                                output.put({"type": "source", "source": source})
                                log("source=" + source)
                            elif p.get("type") in ("phone_ping", "calibration_ack", "phone_config", "phone_ack") and phone_addr and p.get("session") == phone_session:
                                data = json.dumps(p, separators=(",", ":"), allow_nan=False).encode("utf-8")
                                if len(data) <= MAX_PHONE:
                                    phone.sendto(data, phone_addr)
                        except (ValueError, TypeError, socket.error):
                            pass
            if levels in readable:
                try:
                    p = json.loads(levels.recv(1024), parse_constant=reject_constant)
                    if isinstance(p, dict) and isinstance(p.get("level"), dict):
                        p["type"] = "level"
                        output.put(p, "level")
                except (ValueError, TypeError):
                    pass
            if phone in readable:
                batch, newest = [], None
                # Bound work under a flood; normal 60 Hz traffic drains fully per wakeup.
                for _ in range(256):
                    try:
                        data, addr = phone.recvfrom(MAX_PHONE + 1)
                    except socket.error as error:
                        if error.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                            break
                        raise
                    p = phone_packet(data)
                    if not p:
                        continue
                    if phone_addr and addr != phone_addr and time.time() - phone_seen < 3:
                        continue
                    if p["session"] in retired:
                        continue
                    if p["session"] != phone_session:
                        # Only stream packets establish identity; a delayed control cannot steal it.
                        if p["type"] not in ("phone_pose", "phone_status"):
                            continue
                        if phone_session:
                            retired = (retired + [phone_session])[-16:]
                        phone_session, phone_seq = p["session"], -1
                    if p["type"] in ("phone_pose", "phone_status"):
                        if p["seq"] <= phone_seq:
                            continue
                        phone_seq = p["seq"]
                    phone_addr, phone_seen = addr, time.time()
                    if p["type"] == "phone_status" and "calibReason" in p:
                        # Log calibration progress when the step or blocking reason changes (at most twice a second).
                        key = (p.get("calibStep"), p.get("calibReason"))
                        if key != calib_key and time.time() - calib_logged > 0.5:
                            calib_key, calib_logged = key, time.time()
                            progress, ratio = p.get("calibProgress"), p.get("markerRatio")
                            log("phone calibration: view %s/3, %s, progress %s, marker tracked %s | %s" % (
                                p["calibStep"] + 1 if integer(p.get("calibStep")) else "?", p.get("calibReason"),
                                "%.0f%%" % (progress * 100) if number(progress) else "?",
                                "%.0f%%" % (ratio * 100) if number(ratio) else "?",
                                (p.get("calibText") if short_text(p.get("calibText"), 200) else "")))
                    if p["type"] == "phone_pose":
                        if newest is not None:
                            batch[newest] = None
                        newest = len(batch)
                    batch.append(p)
                for p in batch:
                    if p:
                        output.put(p, "phone_pose" if p["type"] == "phone_pose" else None)
                        sent += 1
            if udp in readable:
                try:
                    p = json.loads(udp.recv(8192), parse_constant=reject_constant)
                    if source == "webcam" and isinstance(p, dict) and all(number(p.get(k)) for k in ("sentMs", "capturedMs", "detectMs")):
                        p["type"] = "webcam"
                        output.put(p, "webcam")
                        sent += 1
                        stats.append(p)
                        if p["sentMs"] - stats[0]["sentMs"] >= 5000:
                            try:
                                log_stats(stats)
                            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                                pass
                            stats = []
                        stats = stats[-600:]
                except (ValueError, TypeError):
                    pass
    except (EOFError, socket.error) as error:
        log("app disconnected (%s), %d packets sent" % (error or "closed", sent))
    finally:
        worker.done = True
        worker.join(12)
        udp.close()
        levels.close()
        phone.close()


def shutdown(signum, unused_frame):
    # Unwind serve() so a deploy/restart releases the camera and ends any conversation.
    raise SystemExit(0)


def main():
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", WS_PORT))
    server.listen(1)
    log("listening on ws://127.0.0.1:%d" % WS_PORT)
    while True:
        conn, _ = server.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            if handshake(conn):
                log("app connected")
                serve(conn)
        except socket.error as error:
            log("connection error: %s" % error)
        finally:
            conn.close()


if __name__ == "__main__":
    main()
