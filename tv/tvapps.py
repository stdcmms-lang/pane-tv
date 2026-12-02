# The TV's apps and inputs, through webOS's application manager (we run as root on the TV).

from __future__ import print_function

import json
import os
import subprocess

LUNA_TIMEOUT_MS = 3000
NOT_OFFERED = ("com.panetv.app",)  # the app the assistant lives in: opening it changes nothing


def luna(uri, payload):
    """One call to a webOS service: its reply, or {} if there was none."""
    try:
        with open(os.devnull) as devnull:  # luna-send misbehaves with no stdin
            process = subprocess.Popen(["luna-send", "-n", "1", "-w", str(LUNA_TIMEOUT_MS), uri, json.dumps(payload)],
                                       stdin=devnull, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            out = process.communicate()[0]
        return json.loads(out)
    except (OSError, ValueError):
        return {}


def list_apps():
    """{name as shown on the TV: app id} for everything it can open: apps, Live TV and the HDMI inputs."""
    apps = {}
    for point in luna("luna://com.webos.applicationManager/listLaunchPoints", {}).get("launchPoints", []):
        if point.get("title") and point.get("id") and point["id"] not in NOT_OFFERED:
            apps[point["title"]] = point["id"]
    apps["Live TV"] = "com.webos.app.livetv"
    # Inputs by their labels ("HDMI 1", or what you've renamed them to).
    for device in luna("luna://com.webos.service.eim/getAllInputStatus", {}).get("devices", []):
        if (device.get("id") or "").startswith("HDMI") and device.get("label") and device.get("appId"):
            apps[device["label"]] = device["appId"]
    return apps


def foreground():
    """The id of the app on screen, or None."""
    return luna("luna://com.webos.applicationManager/getForegroundAppInfo", {}).get("appId")


def open_app(app_id):
    """Brings an app to the front. None if it worked, else what went wrong."""
    reply = luna("luna://com.webos.applicationManager/launch", {"id": app_id})
    return None if reply.get("returnValue") else reply.get("errorText") or "no reply from the TV"
