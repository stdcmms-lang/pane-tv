"""Real local UDP + socketpair WebSocket integration with stubbed hardware processes."""
import json
import socket
import struct
import threading
import time
import unittest
from test_relay import relay, packet


class RelayIntegration(unittest.TestCase):
    def test_phone_webcam_voice_and_control_paths(self):
        def free_port():
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(('127.0.0.1',0)); port = s.getsockname()[1]; s.close(); return port
        try:
            relay.TRACK_PORT, relay.LEVELS_PORT, relay.PHONE_PORT = [free_port() for _ in range(3)]
        except PermissionError:
            self.skipTest('Sandbox prohibits localhost UDP bind; run this test outside the sandbox')
        calls = []
        class Tracker:
            stopped = False
            def poll(self): return 0 if self.stopped else None
            def terminate(self): self.stopped = True; calls.append('stop')
            def wait(self): pass
        def start(): calls.append('start'); return Tracker()
        relay.start_tracker = start
        a, b = socket.socketpair(); b.settimeout(2)
        errors = []
        def run():
            try: relay.serve(a)
            except Exception as error: errors.append(error)
            finally: a.close()
        thread = threading.Thread(target=run); thread.start()
        phone = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); phone.settimeout(2)
        webcam = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        def exact(n):
            data=b''
            while len(data)<n: data+=b.recv(n-len(data))
            return data
        def message():
            op,n=struct.unpack('!BB',exact(2)); n &= 127
            if n==126: n=struct.unpack('!H',exact(2))[0]
            if n==127: n=struct.unpack('!Q',exact(8))[0]
            data=exact(n)
            return json.loads(data) if op&15==1 else data
        def until(kind):
            for _ in range(100):
                p=message()
                if isinstance(p,dict) and p.get('type')==kind: return p
            self.fail('missing '+kind)
        def command(p):
            data=json.dumps(p).encode(); mask=b'abcd'
            masked=bytes(c^mask[i%4] for i,c in enumerate(data))
            head=bytes([0x81,0x80|len(data)]) if len(data)<126 else struct.pack('!BBH',0x81,0xfe,len(data))
            b.sendall(head+mask+masked)
        def send(p): phone.sendto(json.dumps(p).encode(),('127.0.0.1',relay.PHONE_PORT))
        try:
            self.assertEqual(message()['type'],'settings')
            command(dict(type='source',source='phone')); self.assertEqual(until('source')['source'],'phone')
            for data in [b'[]',b'{',b'x'*1300,b'{"v":1,"type":"phone_pose"}']:
                phone.sendto(data,('127.0.0.1',relay.PHONE_PORT))
            send(packet()); self.assertEqual(until('phone_pose')['seq'],1)
            self.assertEqual(calls,[])
            command(dict(type='phone_ping',v=1,session='test-session',id='ping',b1=5))
            ping=json.loads(phone.recv(1200)); self.assertEqual(ping['id'],'ping')
            send(dict(type='phone_pong',v=1,session='test-session',id='ping',b1=5,p2=10,p3=10.001))
            self.assertEqual(until('phone_pong')['p2'],10)
            send(dict(type='calibration_request',v=1,session='test-session',requestID='show',action='show',controlSeq=1,revision=1))
            self.assertEqual(until('calibration_request')['action'],'show')
            command(dict(type='calibration_ack',v=1,session='test-session',requestID='show',shown=True))
            self.assertTrue(json.loads(phone.recv(1200))['shown'])
            status=packet(2); status.update(type='phone_status',tracking='limited'); del status['eye']; del status['velocity']
            send(status); self.assertEqual(until('phone_status')['tracking'],'limited')
            webcam.sendto(b'{"level":{"ai":0.5}}',('127.0.0.1',relay.LEVELS_PORT))
            self.assertEqual(until('level')['level']['ai'],.5)
            command(dict(type='source',source='webcam')); until('source')
            time.sleep(.08); self.assertEqual(calls,['start'])
            webcam.sendto(b'{"found":false,"sentMs":1,"capturedMs":0,"detectMs":1}',('127.0.0.1',relay.TRACK_PORT))
            self.assertFalse(until('webcam')['found'])
            command(dict(type='source',source='phone')); until('source')
            time.sleep(.12); self.assertEqual(calls,['start','stop'])
            send(packet(3)); self.assertEqual(until('phone_pose')['seq'],3)
        finally:
            b.close(); phone.close(); webcam.close(); thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors,[])
