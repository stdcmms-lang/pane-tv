# Where each turn's latency goes, from the TV's logs (fetched by ./tv.sh report).
# Usage: python3 tools/report.py [--last N]

import json
import os
import sys

path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs", "sessions.jsonl")
last = int(sys.argv[sys.argv.index("--last") + 1]) if "--last" in sys.argv else None

if not os.path.exists(path):
    sys.exit("No logs yet: run ./tv.sh logs")

entries = []
for line in open(path):
    try:
        entries.append(json.loads(line))
    except ValueError:
        pass

sessions = {}
for entry in entries:
    sid = entry.get("sessionId")
    if not sid:
        continue
    session = sessions.setdefault(sid, {"id": sid, "turns": [], "delegations": [], "errors": []})
    kind = entry.get("type")
    if kind == "session_start":
        session["start"] = entry
    elif kind == "session_end":
        session["end"] = entry
    elif kind == "turn":
        session["turns"].append(entry)
    elif kind == "delegation":
        session["delegations"].append(entry)
    elif kind == "error":
        session["errors"].append(entry)
chosen = list(sessions.values())[-last:] if last else list(sessions.values())
if not chosen:
    sys.exit("No sessions logged yet.")


def ms(value):
    return "-" if value is None else "%d" % round(value)


def cell(value, width=6):
    return ms(value).rjust(width)


def quantile(values, q):
    values = sorted(v for v in values if v is not None)
    return values[min(len(values) - 1, int(q * len(values)))] if values else None


for session in chosen:
    start, end = session.get("start", {}), session.get("end", {})
    print("\nSession %s  %s  %d turns%s" % (session["id"], (start or end).get("at", "?")[:16].replace("T", " "),
                                           len(session["turns"]), "  ended: %s" % end["reason"] if end else ""))
    if start:
        print("  startup (ms): %s" % "  ".join("%s %s" % kv for kv in sorted(start.get("startupMs", {}).items(), key=lambda kv: kv[1])))
    if session["turns"]:
        print("  turn    e2e = OpenAI+net + buffer + playback + spk/mic | you said")
        for turn in session["turns"]:
            print("  %4d %s   %s %s %s %s | %s%s" % (
                turn["turn"], cell(turn.get("e2eMs")), cell(turn.get("firstAudioMs"), 9), cell(turn.get("cushionMs"), 8),
                cell(turn.get("playbackMs"), 8), cell(turn.get("loopExtraMs"), 7),
                "[lookup] " if turn.get("delegated") else "", (turn.get("userText") or "")[-60:]))
    for work in session["delegations"]:
        print("  lookup %s in %s ms%s" % (work.get("status"), ms(work.get("ms")), ", web search" if work.get("searched") else ""))
    for error in session["errors"]:
        print("  error %s: %s" % (error.get("code"), error.get("message")))
    if end:
        print("  %s s long, %s s billed; playback gaps %s (%s ms), jitter buffer %s ms, reference slips %s" % (
            end.get("durationS"), end.get("billedSeconds"), end.get("underruns"), end.get("underrunMs"),
            end.get("jitterMs"), end.get("refSlips")))

turns = [t for s in chosen for t in s["turns"] if not t.get("delegated")]
if turns:
    print("\nWhere the time goes, median over %d turns without lookups [p90]:" % len(turns))
    for label, key in (("heard after (e2e)", "e2eMs"), ("  OpenAI + network", "firstAudioMs"),
                       ("  jitter buffer", "cushionMs"), ("  PulseAudio playback", "playbackMs"),
                       ("  LG DSP + air + mic", "loopExtraMs"), ("reply text after", "replyTextAfterMs")):
        values = [t.get(key) for t in turns]
        print("  %-22s %s ms  [%s]" % (label, cell(quantile(values, 0.5)), ms(quantile(values, 0.9))))
