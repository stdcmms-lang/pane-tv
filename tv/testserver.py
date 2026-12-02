# Serves this folder on 127.0.0.1:8080 and prints whatever pages POST to /log.
# The TV's Python 2.7 has no BaseHTTPServer, so this is a tiny socket server.
# Usage (on the TV): python2.7 testserver.py

from __future__ import print_function

import os
import socket
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".json": "application/json"}


def respond(conn, status, body=b"", content_type="text/plain"):
    head = "HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %d\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n"
    conn.sendall((head % (status, content_type, len(body))).encode() + body)


def handle(conn):
    try:
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
        head, _, body = data.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        method, path = lines[0].split(" ")[:2]
        headers = dict(line.split(": ", 1) for line in lines[1:] if ": " in line)
        length = int(headers.get("Content-Length", headers.get("content-length", "0")))
        while len(body) < length:
            body += conn.recv(4096)
        if method == "POST" and path == "/log":
            print("page: %s" % body.decode("utf-8", "replace"))
            sys.stdout.flush()
            respond(conn, "204 No Content")
            return
        print("GET %s" % path)
        sys.stdout.flush()
        name = os.path.normpath(path.split("?")[0].lstrip("/") or "index.html")
        full = os.path.join(HERE, name)
        if name.startswith("..") or not os.path.isfile(full):
            respond(conn, "404 Not Found")
            return
        with open(full, "rb") as f:
            respond(conn, "200 OK", f.read(), TYPES.get(os.path.splitext(name)[1], "application/octet-stream"))
    finally:
        conn.close()


def main():
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 8080))
    server.listen(8)
    print("serving %s on http://127.0.0.1:8080" % HERE)
    sys.stdout.flush()
    while True:
        conn, _ = server.accept()
        thread = threading.Thread(target=handle, args=(conn,))
        thread.daemon = True
        thread.start()


if __name__ == "__main__":
    main()
