# Packages app/ as a webOS IPK (what ares-package makes): an ar archive with
# debian-binary, control.tar.gz and data.tar.gz, the app under
# usr/palm/applications/<id>/ and its package info under usr/palm/packages/<id>/.
# Usage: python3 tools/make_ipk.py [app dir] [output dir]

import io
import json
import os
import sys
import tarfile
import time

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(root, "app")
out_dir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(root, "build")
info = json.load(open(os.path.join(app_dir, "appinfo.json")))
app_id, version = info["id"], info["version"]
now = int(time.time())


def add_bytes(tar, name, data, mode=0o644):
    entry = tarfile.TarInfo(name)
    entry.size, entry.mtime, entry.mode = len(data), now, mode
    tar.addfile(entry, io.BytesIO(data))


def add_dir(tar, name):
    entry = tarfile.TarInfo(name)
    entry.type, entry.mtime, entry.mode = tarfile.DIRTYPE, now, 0o755
    tar.addfile(entry)


def targz(fill):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT) as tar:
        fill(tar)
    return buf.getvalue()


def data(tar):
    app_root = "./usr/palm/applications/%s/" % app_id
    pkg_root = "./usr/palm/packages/%s/" % app_id
    for d in ("./usr/", "./usr/palm/", "./usr/palm/applications/", app_root, "./usr/palm/packages/", pkg_root):
        add_dir(tar, d)
    for name in sorted(os.listdir(app_dir)):
        path = os.path.join(app_dir, name)
        if os.path.isfile(path) and not name.startswith("."):
            add_bytes(tar, app_root + name, open(path, "rb").read())
    package_info = {"app": app_id, "id": app_id, "loc_name": info.get("title", app_id),
                    "package_format_version": 2, "vendor": info.get("vendor", ""), "version": version}
    add_bytes(tar, pkg_root + "packageinfo.json", json.dumps(package_info, indent=2).encode())


data_tgz = targz(data)
control = ("Package: %s\nVersion: %s\nSection: misc\nPriority: optional\nArchitecture: all\n"
           "Installed-Size: %d\nMaintainer: %s\nDescription: %s\n"
           "webOS-Package-Format-Version: 2\nwebOS-Packager-Version: x.y.x\n"
           % (app_id, version, max(1, len(data_tgz) // 1024), info.get("vendor", "unknown"), info.get("title", app_id)))
control_tgz = targz(lambda tar: add_bytes(tar, "./control", control.encode()))


def ar_member(name, payload):
    header = "%-16s%-12d%-6d%-6d%-8s%-10d`\n" % (name, now, 0, 0, "100644", len(payload))
    return header.encode() + payload + (b"\n" if len(payload) % 2 else b"")


os.makedirs(out_dir, exist_ok=True)
out = os.path.join(out_dir, "%s_%s_all.ipk" % (app_id, version))
with open(out, "wb") as f:
    f.write(b"!<arch>\n")
    f.write(ar_member("debian-binary", b"2.0\n"))
    f.write(ar_member("control.tar.gz", control_tgz))
    f.write(ar_member("data.tar.gz", data_tgz))
print(out)
