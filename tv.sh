#!/bin/bash
# Pane TV from the Mac. Everything runs on the TV (and on the optional iPhone tracker); this copies it there and starts it.
# Settings live in .env (copy .env.example): TV_HOST, TV_MAC and IOS_TEAM are used here, the rest by the assistant on the TV.
#   ./tv.sh deploy          copy tv/ (and facetrack, once built) to the TV
#   ./tv.sh key             copy the assistant's settings in .env (API key included) to the TV, readable only by root
#   ./tv.sh install-app     package app/ and install it on the TV through Homebrew Channel (after deploy)
#   ./tv.sh app [ball|camera|grid] [webcam|phone]   start the relay and open the app; Yellow talks to the assistant
#   ./tv.sh talk [--record] talk to the assistant from the terminal, with captions (Ctrl-C ends it)
#   ./tv.sh build           cross-compile facetrack, the webcam face tracker, for the TV (needs zig)
#   ./tv.sh run             facetrack + the native window renderer on the TV (any remote button stops it)
#   ./tv.sh snapshot        save what the webcam sees to ./snapshot.jpg
#   ./tv.sh track           print raw face tracking stats for 10 s
#   ./tv.sh ios DEVICE_ID   build, sign and install the iPhone tracker (or set IOS_DEVICE_ID)
#   ./tv.sh logs            copy the assistant's logs to ./logs
#   ./tv.sh report          logs + latency summary
#   ./tv.sh calibrate       measure the speaker -> mic loop
#   ./tv.sh ssh             open a shell on the TV
#   ./tv.sh wake            wake the TV from standby (Wake-on-LAN); talk does this itself
set -euo pipefail
cd "$(dirname "$0")"

# A setting from the environment, else from .env.
setting() { [ -f .env ] || return 0; sed -n "s/^$1=//p" .env | tr -d '\r' | tail -1; }
TV_HOST="${TV_HOST:-$(setting TV_HOST)}"
TV_MAC="${TV_MAC:-$(setting TV_MAC)}"
TV_SSH_CONTROL="${TV_SSH_CONTROL:-$(setting TV_SSH_CONTROL)}"
IOS_TEAM="${IOS_TEAM:-$(setting IOS_TEAM)}"
IOS_BUNDLE_ID="${IOS_BUNDLE_ID:-$(setting IOS_BUNDLE_ID)}"

TV="$TV_HOST"
TV_IP="${TV#*@}"
DIR="${TV_DIR:-/home/root/pane-tv}"
APP_ID=$(python3 -I -c "import json;print(json.load(open('app/appinfo.json'))['id'])")
APP_DIR=/media/developer/apps/usr/palm/applications/$APP_ID
# Reuse one SSH connection, so the password is asked for once an hour at most.
OPTS=(-o ControlMaster=auto -o ControlPath="${TV_SSH_CONTROL:-$HOME/.ssh/pane-tv-%r@%h}" -o ControlPersist=1h)
SSH=(ssh "${OPTS[@]}" "$TV")
SSH_TTY=(ssh -t "${OPTS[@]}" "$TV")  # with a terminal, so Ctrl-C reaches the TV
# luna-send only prints when it has a terminal
luna() { ssh -tt "${OPTS[@]}" "$TV" "luna-send -n 1 -f $1 '$2'; exit" 2>/dev/null | grep -v "Shared connection"; }

usage() { sed -n '2,/^set -euo/p' "$0" | grep '^#' | sed 's/^# \{0,1\}//'; exit 1; }

# Wakes the TV if it's in standby (it drops off the network there) and waits for SSH.
wake() {
  nc -z -G 2 "$TV_IP" 22 2>/dev/null && return 0
  [ -n "$TV_MAC" ] || { echo "The TV isn't answering: switch it on (or put its MAC address in .env as TV_MAC for Wake-on-LAN)"; return 1; }
  echo "TV is asleep: sending Wake-on-LAN to $TV_MAC"
  python3 -I -c '
import socket, sys
mac = bytes.fromhex(sys.argv[1].replace(":", ""))
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
for _ in range(3):
    s.sendto(b"\xff" * 6 + mac * 16, ("255.255.255.255", 9))
' "$TV_MAC"
  for _ in $(seq 30); do
    nc -z -G 2 "$TV_IP" 22 2>/dev/null && { echo "TV is awake"; return 0; }
    sleep 1
  done
  echo "The TV didn't wake up: switch it on with the remote"
  return 1
}

CMD="${1:-}"
case "$CMD" in ""|build|ios) ;; *) [ -n "$TV" ] || { echo "Put your TV's address in .env, e.g. TV_HOST=root@192.168.1.20" >&2; exit 1; };; esac

case "$CMD" in
  deploy)
    # Close the app first, so the relay lets go of the camera and any conversation.
    luna luna://com.webos.applicationManager/closeByAppId "{\"id\":\"$APP_ID\"}" >/dev/null || true
    EXTRA=()
    if [ -f facetrack/facetrack ]; then EXTRA=(-C ../facetrack facetrack); else echo "No facetrack yet (./tv.sh build): webcam tracking won't run; the phone tracker and the assistant will"; fi
    COPYFILE_DISABLE=1 tar --no-xattrs --exclude '*.pyc' --exclude __pycache__ -cf - -C tv . "${EXTRA[@]}" |
      "${SSH[@]}" "mkdir -p $DIR && tar xof - -C $DIR 2>/dev/null; chmod +x $DIR/run.sh; [ ! -f $DIR/facetrack ] || chmod +x $DIR/facetrack; echo deployed to $DIR"
    # Stop the old relay; the next 'app' command starts the newly copied one.
    "${SSH[@]}" "if [ -f /tmp/relay.pid ]; then P=\$(cat /tmp/relay.pid); kill \$P 2>/dev/null || true; for i in \$(seq 15); do kill -0 \$P 2>/dev/null || break; sleep 1; done; rm -f /tmp/relay.pid; fi"
    ;;
  key)
    [ -f .env ] || { echo "No .env here: copy .env.example to .env and add your key"; exit 1; }
    grep -E '^[A-Z_]+=' .env | grep -Ev '^(TV|IOS)_' | "${SSH[@]}" "mkdir -p $DIR && umask 077 && cat > $DIR/.env && echo settings copied"
    ;;
  install-app)
    IPK=$(python3 -I tools/make_ipk.py)
    HASH=$(shasum -a 256 "$IPK" | cut -d' ' -f1)
    VERSION=$(python3 -I -c "import json;print(json.load(open('app/appinfo.json'))['version'])")
    "${SSH[@]}" "[ -f $DIR/testserver.py ] || { echo 'run ./tv.sh deploy first' >&2; exit 1; }"
    "${SSH[@]}" "cat > $DIR/app.ipk && cd $DIR && (python2.7 testserver.py >/dev/null 2>&1 & echo \$! > /tmp/ipkserver.pid)" < "$IPK"
    sleep 1
    # Homebrew Channel downloads it from the TV's own little web server, checks the hash, installs it.
    ssh -tt "${OPTS[@]}" "$TV" "luna-send -i -f luna://org.webosbrew.hbchannel.service/install '{\"ipkUrl\":\"http://127.0.0.1:8080/app.ipk\",\"ipkHash\":\"$HASH\"}' & P=\$!; for i in \$(seq 30); do sleep 1; grep -q '\"$VERSION\"' $APP_DIR/appinfo.json 2>/dev/null && break; done; kill \$P; exit" 2>/dev/null | grep -E "statusText|errorText|finished" | uniq || true
    "${SSH[@]}" "kill \$(cat /tmp/ipkserver.pid) 2>/dev/null; rm -f $DIR/app.ipk; grep version $APP_DIR/appinfo.json"
    ;;
  app)
    VIEW="${2:-ball}"
    SOURCE="${3:-webcam}"
    case "$VIEW" in ball|camera|grid) ;; *) echo "Unknown view: $VIEW" >&2; exit 1;; esac
    case "$SOURCE" in webcam|phone) ;; *) echo "Unknown source: $SOURCE" >&2; exit 1;; esac
    "${SSH[@]}" "[ -f /tmp/relay.pid ] && kill -0 \$(cat /tmp/relay.pid) 2>/dev/null || (cd $DIR && python2.7 -u relay.py > /tmp/relay.log 2>&1 & echo \$! > /tmp/relay.pid)"
    luna luna://com.webos.applicationManager/launch "{\"id\":\"$APP_ID\",\"params\":{\"view\":\"$VIEW\",\"source\":\"$SOURCE\"}}" | grep -E "returnValue|errorText"
    ;;
  talk)
    shift
    wake
    "${SSH_TTY[@]}" "cd $DIR && exec python2.7 -u live.py $*"
    ;;
  build)
    facetrack/build.sh
    ;;
  run)
    shift
    "${SSH_TTY[@]}" "$DIR/run.sh $*"
    ;;
  snapshot)
    mkdir -p build
    "${SSH[@]}" "cd $DIR && ./facetrack --snapshot /tmp/face.ppm 2>/dev/null & P=\$!; sleep 2; kill \$P; cat /tmp/face.ppm" > build/snapshot.ppm
    sips -s format jpeg build/snapshot.ppm --out snapshot.jpg >/dev/null && echo "saved snapshot.jpg"
    ;;
  track)
    "${SSH[@]}" "cd $DIR && ./facetrack --bench 2>&1 & P=\$!; sleep 10; kill \$P"
    ;;
  ios)
    DEVICE="${2:-${IOS_DEVICE_ID:-}}"
    [ -n "$DEVICE" ] || { echo 'Usage: ./tv.sh ios DEVICE_ID (find it with xcrun devicectl list devices)' >&2; exit 1; }
    [ -n "$IOS_TEAM" ] || { echo "Put your Apple developer team ID in .env as IOS_TEAM (Xcode > Settings > Accounts)" >&2; exit 1; }
    python3 tools/make_marker.py
    (cd ios && xcodegen generate)
    xcodebuild -project ios/TVWindowTracker.xcodeproj -scheme TVWindowTracker -destination "id=$DEVICE" \
      -derivedDataPath ios/build -allowProvisioningUpdates DEVELOPMENT_TEAM="$IOS_TEAM" \
      ${IOS_BUNDLE_ID:+PRODUCT_BUNDLE_IDENTIFIER="$IOS_BUNDLE_ID"} build
    xcrun devicectl device install app --device "$DEVICE" ios/build/Build/Products/Debug-iphoneos/TVWindowTracker.app
    ;;
  logs)
    mkdir -p logs
    "${SSH[@]}" "cat $DIR/logs/sessions.jsonl 2>/dev/null" > logs/sessions.jsonl
    echo "logs/sessions.jsonl: $(wc -l < logs/sessions.jsonl) entries"
    ;;
  report)
    "$0" logs
    python3 tools/report.py "${@:2}"
    ;;
  calibrate)
    mkdir -p build
    "${SSH[@]}" "cd $DIR && python2.7 calibrate.py"
    "${SSH[@]}" "cat /tmp/calibration.raw" > build/calibration.raw
    "${SSH[@]}" "cat /tmp/calibration.json" > build/calibration.json
    python3 tools/calibration.py build/calibration.raw build/calibration.json
    ;;
  ssh)
    "${SSH_TTY[@]}"
    ;;
  wake)
    wake
    ;;
  *)
    usage
    ;;
esac
