"""Local, dependency-free protocol tests. Does not touch facetrack or any devices."""
import importlib.util
import json
from pathlib import Path
import socket
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('relay', ROOT / 'tv/relay.py')
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)


def packet(seq=1):
    return dict(type='phone_pose', v=1, session='test-session', revision=1, seq=seq,
                captureTime=10.0, sendTime=10.02, eye=[0, .74, 1.91], velocity=[.1, 0, 0],
                tracking='normal', reason='none', calibration='valid', markerVisible=False)


class RelayTests(unittest.TestCase):
    def test_validation(self):
        self.assertIsNotNone(relay.phone_packet(json.dumps(packet()).encode()))
        for data in [b'[]', b'null', b'{', b'x'*1200, b'{"v":1}', b'{"type":"webcam"}']:
            self.assertIsNone(relay.phone_packet(data))
        for change in [dict(eye=[float('nan'),0,1]), dict(extra=float('inf')), dict(seq=-1), dict(seq=True),
                       dict(tracking='limited'), dict(velocity=[0,1]), dict(revision='1'), dict(sendTime=9),
                       dict(eye=[0,0,-1]), dict(type='phone_status'), dict(type=[]), dict(session={})]:
            p = packet(); p.update(change)
            self.assertIsNone(relay.phone_packet(json.dumps(p).encode()), change)
        p = packet(); p.update(type='phone_status', tracking='limited'); del p['eye']; del p['velocity']
        self.assertIsNotNone(relay.phone_packet(json.dumps(p).encode()))

    def test_output_preserves_partial_frame(self):
        class SlowSocket:
            def __init__(self): self.data = b''
            def send(self, data): self.data += data[:7]; return min(7,len(data))
        output, conn = relay.Output(), SlowSocket()
        p1, p2, p3 = packet(1), packet(2), packet(3)
        output.put(p1, 'pose'); output.flush(conn)
        output.put(p2, 'pose'); output.put(p3, 'pose')
        self.assertEqual(len(output.pending),1)
        while output.pending or output.active: output.flush(conn)
        expected = b''.join(relay.frame(json.dumps(p,separators=(',',':'),allow_nan=False).encode()) for p in [p1,p3])
        self.assertEqual(conn.data,expected)

    def test_source_owns_tracker_lifecycle(self):
        calls = []
        class Tracker:
            stopped = False
            def poll(self): return 0 if self.stopped else None
            def terminate(self): self.stopped = True; calls.append('stop')
            def wait(self): pass
        def start(): calls.append('start'); return Tracker()
        class Voice:
            def running(self): return False
            def stop(self, wait=0): pass
        worker = relay.Processes()
        with mock.patch.object(relay, 'start_tracker', start), mock.patch.object(relay, 'Voice', Voice):
            worker.source = 'phone'; worker.start()
            try:
                time.sleep(.06); self.assertEqual(calls, [])
                worker.source = 'webcam'
                for _ in range(50):
                    if calls: break
                    time.sleep(.01)
                self.assertEqual(calls, ['start'])
                worker.source = 'phone'
                for _ in range(50):
                    if len(calls) > 1: break
                    time.sleep(.01)
                time.sleep(.08)
                self.assertEqual(calls, ['start', 'stop'])
            finally:
                worker.done = True; worker.join(1)
            self.assertFalse(worker.is_alive())

    def test_queue_is_bounded(self):
        q = relay.Output()
        with self.assertRaises(EOFError):
            for i in range(130): q.put({'type':'phone_status','seq':i})


if __name__ == '__main__':
    unittest.main()
