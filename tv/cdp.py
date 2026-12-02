# A small client for Chromium's DevTools protocol, which the TV's web app manager serves on
# port 9998 (web apps are inspectable because /var/luna/preferences/debug_system_apps exists).
# One owner at a time: commands are sent and their replies awaited on the caller's thread;
# anything else that arrives meanwhile (protocol events) is kept briefly and otherwise ignored.

from __future__ import print_function

import json
import os
import socket
import sys
import time
import urllib2
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import websocket  # noqa: E402  (vendored websocket-client 0.59.0)

DEVTOOLS = "http://127.0.0.1:9998"

# webOS remote keys as the page sees them (key, code, keyCode).
KEYS = {
    "left": ("ArrowLeft", "ArrowLeft", 37),
    "up": ("ArrowUp", "ArrowUp", 38),
    "right": ("ArrowRight", "ArrowRight", 39),
    "down": ("ArrowDown", "ArrowDown", 40),
    "ok": ("Enter", "Enter", 13),
    "back": ("GoBack", "GoBack", 461),  # LG's Back button
}


class CdpError(Exception):
    pass


def pages(timeout=3.0):
    """The inspectable pages: [{"url", "title", "webSocketDebuggerUrl", ...}]."""
    try:
        return json.loads(urllib2.urlopen(DEVTOOLS + "/json", timeout=timeout).read())
    except (urllib2.URLError, socket.error, ValueError) as error:
        raise CdpError("devtools unavailable: %s" % error)


class Page(object):
    def __init__(self, ws_url, timeout=3.0):
        self.ws_url = ws_url
        try:
            self.ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
        except (websocket.WebSocketException, socket.error) as error:
            raise CdpError("can't attach: %s" % error)
        self.next_id = 0
        self.events = deque(maxlen=100)

    def call(self, method, params=None, timeout=2.0):
        """Sends one command and waits for its reply, at most `timeout` seconds."""
        if self.ws is None:
            raise CdpError("disconnected")
        self.next_id += 1
        my_id = self.next_id
        deadline = time.time() + timeout
        try:
            self.ws.send(json.dumps({"id": my_id, "method": method, "params": params or {}}))
            while True:
                left = deadline - time.time()
                if left <= 0:
                    raise CdpError("%s timed out" % method)
                self.ws.settimeout(left)
                message = json.loads(self.ws.recv())
                if message.get("id") == my_id:
                    if "error" in message:
                        raise CdpError("%s: %s" % (method, message["error"].get("message")))
                    return message.get("result", {})
                if "method" in message:
                    self.events.append(message)
        except websocket.WebSocketTimeoutException:
            raise CdpError("%s timed out" % method)
        except (websocket.WebSocketException, socket.error, ValueError) as error:
            self.close()
            raise CdpError("disconnected during %s: %s" % (method, error))

    def evaluate(self, expression, timeout=2.0):
        """Runs JavaScript in the page and returns its (JSON-able) value."""
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True}, timeout)
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            raise CdpError("page script failed: %s" % ((details.get("exception") or {}).get("description") or details.get("text")))
        return (result.get("result") or {}).get("value")

    def key(self, name):
        """Presses and releases one remote key. Not retried: it may already have happened."""
        key, code, keycode = KEYS[name]
        for kind in ("rawKeyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", {"type": kind, "key": key, "code": code,
                                                 "windowsVirtualKeyCode": keycode, "nativeVirtualKeyCode": keycode})

    def close(self):
        if self.ws is not None:
            try:
                self.ws.close()
            except (websocket.WebSocketException, socket.error):
                pass
            self.ws = None
