#!/usr/bin/env python3
"""Synthetic protocol-v1 sender. No TV deployment needed; compatible with the real relay.
Example: python3 tools/fake_phone.py --host 127.0.0.1 --marker --duration 30
"""
import argparse
import json
import math
from pathlib import Path
import select
import socket
import time
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='192.168.1.95')
    parser.add_argument('--port', type=int, default=5008)
    parser.add_argument('--rate', type=float, default=60)
    parser.add_argument('--duration', type=float, default=0, help='seconds; 0 runs until Ctrl-C')
    parser.add_argument('--marker', action='store_true', help='request show for 5s, then hide')
    parser.add_argument('--limited-every', type=float, default=0, help='send limited status for 2s each N seconds')
    parser.add_argument('--drop-every', type=int, default=0, help='drop every Nth pose to test sequence gaps')
    args = parser.parse_args()
    if not 1 <= args.rate <= 240:
        parser.error('rate must be 1..240')
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.connect((args.host, args.port))
    sock.setblocking(False)
    session, seq = str(uuid.uuid4()), 0
    start = next_frame = time.monotonic()
    next_control = start
    request = str(uuid.uuid4())
    hidden = not args.marker

    def send(p):
        p.update(v=1, session=session)
        data = json.dumps(p, separators=(',', ':'), allow_nan=False).encode()
        assert len(data) < 1200
        try:
            sock.send(data)
        except (BlockingIOError, ConnectionRefusedError):
            pass  # relay may not yet have an open browser

    print('session', session, '→', args.host, args.port, flush=True)
    try:
        while not args.duration or time.monotonic() - start < args.duration:
            now = time.monotonic()
            ready, _, _ = select.select([sock], [], [], max(0, min(0.05, next_frame - now)))
            if ready:
                try:
                    data = sock.recv(1200)
                    received = time.monotonic()
                    p = json.loads(data)
                    if p.get('session') == session and p.get('type') == 'phone_ping':
                        send(dict(type='phone_pong', id=p['id'], b1=p['b1'], p2=received, p3=time.monotonic()))
                    elif p.get('type') in ('phone_config', 'calibration_ack'):
                        print(p, flush=True)
                except (ValueError, ConnectionRefusedError, BlockingIOError):
                    pass
            now = time.monotonic()
            t = now - start
            if now >= next_frame:
                seq += 1
                limited = args.limited_every > 2 and t % args.limited_every < 2
                p = dict(type='phone_status' if limited else 'phone_pose', revision=1, seq=seq,
                         captureTime=now - 0.018, sendTime=now, tracking='limited' if limited else 'normal',
                         reason='insufficientFeatures' if limited else 'none', calibration='valid', markerVisible=args.marker and t < 5)
                if not limited:
                    # Position and derivative use capture time, not send time.
                    u = t - 0.018
                    p.update(eye=[0.25 * math.sin(u * 0.7), 0.74 + 0.08 * math.sin(u * 0.4), 1.91 + 0.12 * math.sin(u * 0.3)],
                             velocity=[0.175 * math.cos(u * 0.7), 0.032 * math.cos(u * 0.4), 0.036 * math.cos(u * 0.3)])
                if not args.drop_every or seq % args.drop_every:
                    send(p)
                next_frame = max(next_frame + 1 / args.rate, now)
            if args.marker and now >= next_control:
                if t >= 5 and not hidden:
                    request = str(uuid.uuid4()); hidden = True
                send(dict(type='calibration_request', requestID=request, action='hide' if hidden else 'show', controlSeq=2 if hidden else 1, revision=1))
                next_control = now + 1
    except KeyboardInterrupt:
        pass
    finally:
        send(dict(type='calibration_request', requestID=str(uuid.uuid4()), action='hide', controlSeq=3, revision=1))
        sock.close()


if __name__ == '__main__':
    main()
