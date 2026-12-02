#!/bin/sh
# On the TV: starts the face tracker and the head-tracked window together.
# Any remote button closes the window, which also stops the tracker.
cd "$(dirname "$0")"
./facetrack --port 5005 2>/tmp/facetrack.log &
TRACKER=$!
trap 'kill $TRACKER 2>/dev/null' EXIT INT TERM
python2.7 -u window.py "$@"
