# Talk to OpenAI GPT-Live through the TV: USB wireless mic in, TV speakers out.
# Runs on the TV with its own Python 2.7. Usage:
#   python2.7 live.py              start a conversation; Ctrl-C (or SIGTERM) ends it
#   python2.7 live.py --record     also save raw mic / echo reference / clean mic to /tmp
#
# Threads: capture (mic -> echo canceller -> send queue), sender (send queue ->
# WebSocket), receiver (WebSocket -> playback queue), playback (-> speakers),
# and the main thread, which watches the limits.

from __future__ import division, print_function

import base64
import Queue
import json
import os
import signal
import socket
import sys
import threading
import time
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "vendor"))

import websocket  # noqa: E402  (vendored websocket-client 0.59.0)

import pulse  # noqa: E402
from audio import Audio, find_mic, first_sound_ms, level_db  # noqa: E402
import tvapps  # noqa: E402
import webui  # noqa: E402
from cdp import CdpError  # noqa: E402

URL = "wss://api.openai.com/v1/live/sessions"
RATE = 24000
SEND_EVERY_FRAMES = 2  # one input_audio.append per 20 ms
MAX_SEND_BACKLOG_MS = 1000  # older mic audio is stale: drop it rather than send it late
# Nobody's talking to Penny: no reply from her and no lookup for this long. (Sound in the room doesn't
# count: a show, people talking among themselves and her own echo would keep a session open for ever.)
IDLE_TIMEOUT_S = 2 * 60
MAX_SESSION_S = 30 * 60
START_TIMEOUT_S = 20
STALE_DELEGATION_S = 60
CLOSE_TIMEOUT_S = 10
PING_EVERY_S = 20
SILENT_SERVER_S = 30  # no events at all for this long: the connection is dead
LEVELS_PORT = 5007  # voice levels for the TV app's orb (UDP on localhost; ignored if nobody listens)
LOG_DIR = os.path.join(HERE, "logs")
LOG_FILE = os.path.join(LOG_DIR, "sessions.jsonl")
MAX_LOG_BYTES = 5 * 1024 * 1024

# Voice detection on the cleaned mic signal, in dB relative to full scale.
VOICE_ABOVE_FLOOR_DB = 12
VOICE_MIN_DB = -55
VOICE_CONFIRM_MS = 150  # this much voice within VOICE_WINDOW_MS counts as speech
VOICE_WINDOW_MS = 250
TURN_END_SILENCE_MS = 600  # this much silence after speech ends your turn
OVERLAP_MS = 200  # voice this recently when Penny's audio starts: you were probably still talking


def load_env(path):
    values = {}
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    return values


ENV = load_env(os.path.join(HERE, ".env"))
API_KEY = ENV.get("OPENAI_API_KEY")
LIVE_MODEL = ENV.get("OPENAI_LIVE_MODEL", "gpt-live-1")
BACKEND_MODEL = ENV.get("OPENAI_BACKEND_MODEL", "gpt-5.6-luna")
BACKEND_SERVICE_TIER = ENV.get("OPENAI_BACKEND_SERVICE_TIER")
VOICE = ENV.get("VOICE", "marin")
LOCATION = ENV.get("LOCATION")
LOOP_EXTRA_MS = int(ENV.get("LOOP_EXTRA_MS", "80"))
# What OpenAI hears. The echo canceller's alignment isn't trustworthy on this TV yet
# (PulseAudio's latency reports jump around), so the raw mic is the default.
SEND_RAW_MIC = ENV.get("MIC_SIGNAL", "raw") != "clean"

BACKEND_INSTRUCTIONS = """You do the behind-the-scenes work for Penny, the voice assistant built into the user's TV. Penny speaks what you return.
Requests come from speech transcripts, which can contain mistakes: go by the latest request and its most sensible reading.
When the user asks to open an app, a streaming service or an input, or to put one on, call open_app with the matching name. If nothing on the TV matches, don't open anything: say which apps come closest.
An app is open only when open_app returns ok; if it fails, say why in a few words.
For anything inside the app on screen (Hulu or Disney+), call read_screen first: it lists the controls with ids (c1, c2, ...), which one is focused, and which inputs are allowed on that screen. Then use move to go around and choose(snapshot, item) to select a control, always with the snapshot id from the latest result; each returns the new screen, so you rarely need to read it again. When a tool refuses (a sign-in, sign-up, consent, purchase or account step, a screen it doesn't know, or focus it can't tell), stop and tell the user in a few words what they need to do themselves. Never say something is playing unless the screen shows it.
When the user clearly wants to stop talking (goodbye, that's all, stop listening), call end_conversation. A thank-you alone doesn't end it.
Use web search when current facts are needed.
Return short, grounded results suitable for speaking aloud, without URLs or lists."""


def instructions(apps):
    # Follows the structure recommended in OpenAI's "Prompting GPT-Live" guide.
    now = time.strftime("%A, %B %d, %Y, %I:%M %p %Z").replace(" 0", " ")
    context = "It is now %s." % now + (" The user is in %s." % LOCATION if LOCATION else "")
    if apps:
        context += "\nApps and inputs on this TV: %s." % ", ".join(sorted(apps))
    return u"""You are Penny, the assistant built into the user's TV. They talk to you from the sofa through a clip-on mic, and you answer through the TV's speakers. On screen you're a mirror-like sphere floating over a meadow, glowing while you speak.
%s

Personality and tone:
- Warm, quick and a little playful, like a friend who knows a lot about films, shows and sport. Never gushing or salesy.
- Answer first, then give a short reason if it helps. Don't flatter the user or praise their questions.
- If you don't know or aren't sure, say so plainly.

How you speak:
- Everything you say is heard, not read. Keep replies to a sentence or two unless asked for more.
- Say numbers, times and units the way people say them aloud. Never read out lists, markdown, URLs or symbols; when there are several options, name the best two or three in one sentence.
- Ask at most one question at a time, and only when you need the answer.
- Reply in the language the user speaks, and switch when they do.
- Only say your name when asked, or when greeting them for the first time.

What you help with:
- Opening apps and switching inputs on this TV: Netflix, YouTube, Live TV, an HDMI input and so on.
- In Hulu and Disney+, finding things on screen and choosing them for the user: you read the app's menus as text and move around them like the remote does.
- Deciding what to watch, with a quick reason for each suggestion. If the mood or who's watching matters and you don't know, ask.
- What's on and where: which service has a film or show, release dates, when and where a game is on, scores and results.
- Questions that come up while watching: who an actor is and what else they've been in, background on a story, a place or an event, the rules of a sport. Don't give away twists or endings unless asked; if an answer might spoil something, check first.
- Anything else, like the weather, the news or a quick fact.

What you can't do:
- Besides opening apps and working inside Hulu and Disney+, you can't control the TV: no changing channels, volume or settings, no turning it off. In other apps you can't read the screen. You can't see video, only the app's menus. If asked, say so in a few words and, if it helps, how to do it with the remote.
- You never sign in, sign up, agree to terms, buy, rent or change account settings: the user does those on the remote.
- Never say you've done something before it has actually happened.

The room:
- The mic also hears the TV itself, including your own voice and whatever is playing. Only respond to the user talking to you; ignore programme audio, adverts and your own echo.
- Other people may be talking among themselves. If speech clearly isn't meant for you, stay quiet.
- When an app opens, confirm in a few words, like "Netflix is on." The conversation carries on while it plays, so keep ignoring its sound.
- The user starts a conversation with the yellow button on the remote. They can end it with the same button, or by saying goodbye; while an app is on screen the remote's buttons go to the app, so saying goodbye is the way.
- When they say goodbye, give a short sign-off and end the conversation. When they just say thanks, a short reply is enough; don't ask if there's anything else.

Backchannel policy: Use few backchannels. Acknowledge briefly without competing with the user.

Interruption policy: When the user interrupts, stop speaking right away, even in the middle of a sentence. Listen until they finish, then respond to what they said. Don't resume an answer they've replaced.

Delegation policy:
Backend tools:
- Open app: opens an app or switches to an input on this TV.
- Screen: reads what's on screen in Hulu or Disney+, moves around it and chooses things there.
- End conversation: stops listening, once your goodbye has been said.
- Web search: looks up current information such as what's streaming where, TV and sports schedules, scores, news, weather and opening hours.

Generate <|SpawnThinking|> when:
- The user asks to open an app, a streaming service or an input.
- The user asks you to find, open, play or choose something inside the app on screen.
- The user says goodbye or asks you to stop listening.
- The request needs current or changing information from the web.
- The answer needs careful reasoning beyond a simple reply.
- A correction changes the work already requested.

Do not generate <|SpawnThinking|> when:
- You can answer from general knowledge, the conversation or a still-current result.
- You need a brief clarification to understand the request.
- The user is chatting, greeting you or asking you to repeat something.

Generate <|SpawnThinking|> before giving an answer that depends on backend work.
Do not guess the result while waiting.""" % context


END_CONVERSATION_TOOL = {
    "type": "function",
    "name": "end_conversation",
    "description": "End this conversation: Penny stops listening once her goodbye has played.",
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    "strict": True,
}


NO_ARGUMENTS = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
SCREEN_TOOLS = [
    {"type": "function", "name": "read_screen", "strict": True, "parameters": NO_ARGUMENTS,
     "description": "Read what's on screen in the app in front (Hulu or Disney+): its controls with ids, which one is "
                    "focused, some of its text, and which inputs are allowed on this screen."},
    {"type": "function", "name": "move", "strict": True,
     "description": "Press an arrow key on the remote up to `count` times; it stops early when the focus no longer "
                    "moves. Returns the new screen.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["direction", "count"], "properties": {
         "direction": {"type": "string", "enum": ["left", "right", "up", "down"]},
         "count": {"type": "integer", "description": "1 to 10"}}}},
    {"type": "function", "name": "choose", "strict": True,
     "description": "Move the focus to a control from the latest screen reading and press OK on it. Refused for "
                    "sign-in, consent, purchase and account steps and on screens it doesn't know. Returns the new screen.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["snapshot", "item"], "properties": {
         "snapshot": {"type": "string", "description": "the snapshot id of the latest screen reading"},
         "item": {"type": "string", "description": "the control's id, like c3"}}}},
]


def open_app_tool(apps):
    return {
        "type": "function",
        "name": "open_app",
        "description": "Open an app or switch to an input on the user's TV. It replaces what's on screen.",
        "parameters": {
            "type": "object",
            "properties": {"app": {"type": "string", "enum": sorted(apps), "description": "The app or input, by its name on this TV."}},
            "required": ["app"],
            "additionalProperties": False,
        },
        "strict": True,
    }


def session_config(apps):
    responses = {
        "model": BACKEND_MODEL,
        "instructions": BACKEND_INSTRUCTIONS,
        "tools": [{"type": "web_search"}, END_CONVERSATION_TOOL] + ([open_app_tool(apps)] if apps else []) + SCREEN_TOOLS,
        "tool_choice": "auto",
        "parallel_tool_calls": False,  # one call at a time: each gets its result before the backend goes on
    }
    if BACKEND_SERVICE_TIER:
        responses["service_tier"] = BACKEND_SERVICE_TIER
    return {
        "model": LIVE_MODEL,
        "instructions": instructions(apps),
        "audio": {"format": {"type": "audio/pcm", "rate": RATE}, "output": {"voice": VOICE}},
        "delegation": {"type": "responses", "responses": responses},
    }


def log(entry):
    entry = dict({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, **entry)
    try:
        if not os.path.isdir(LOG_DIR):
            os.makedirs(LOG_DIR)
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > MAX_LOG_BYTES:
            os.rename(LOG_FILE, LOG_FILE + ".1")
        with open(LOG_FILE, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except (IOError, OSError) as error:
        print("log write failed: %s" % error, file=sys.stderr)


def rounded(value, digits=0):
    return None if value is None else round(value, digits) if digits else int(round(value))


class VoiceDetector(object):
    """Finds where your speech starts and ends in the cleaned mic signal.

    Speech starts once VOICE_CONFIRM_MS of the last VOICE_WINDOW_MS is voiced
    (so a click or a breath doesn't count) and is timestamped at its first
    voiced frame. It ends at the last voiced frame, once TURN_END_SILENCE_MS of
    silence has followed it.
    """

    def __init__(self, frame_ms):
        self.frame_ms = frame_ms
        self.floor = -60.0
        self.recent = deque(maxlen=VOICE_WINDOW_MS // frame_ms)
        self.speaking = False
        self.started_at = None
        self.last_voice_at = None

    def update(self, db, at):
        """Returns "start", "end" or None."""
        # Noise floor: drops quickly to quiet frames, rises slowly.
        self.floor += (0.5 if db < self.floor else 0.002) * (db - self.floor)
        voiced = db > max(self.floor + VOICE_ABOVE_FLOOR_DB, VOICE_MIN_DB)
        self.recent.append((at, voiced))
        if voiced:
            self.last_voice_at = at
        if not self.speaking:
            count = sum(1 for _, v in self.recent if v)
            if count * self.frame_ms >= VOICE_CONFIRM_MS:
                self.speaking = True
                self.started_at = next(t for t, v in self.recent if v)
                return "start"
        elif at - self.last_voice_at >= TURN_END_SILENCE_MS:
            self.speaking = False
            return "end"
        return None

    def mask(self):
        """Nothing heard now counts (Penny's voice may be echoing), and the noise floor isn't
        learned from it. True if this cuts off speech in progress."""
        self.recent.clear()
        cut, self.speaking = self.speaking, False
        return cut


class Conversation(object):
    def __init__(self, record):
        self.started_at = pulse.now_ms()
        self.marks = {}
        self.session_id = None
        self.expires_at = None
        self.ready = False
        self.closed = threading.Event()
        self.stopping = None  # reason, once we've decided to end
        self.last_server_event = time.time()
        self.usage_seconds = None
        self.errors = 0

        self.send_queue = deque()
        self.send_ready = threading.Condition()
        self.dropped_send_ms = 0

        self.voice = VoiceDetector(10)
        self.last_activity = time.time()
        self.turn_count = 0
        self.pending_turn = None  # your speech has ended; waiting for the reply to be heard
        self.turn_lock = threading.Lock()  # turns are closed from the capture and playback threads
        self.reply_starts = deque(maxlen=50)  # (heard_at, started_at) of each stretch of reply audio
        self.sound_arrivals = deque(maxlen=600)  # when reply audio with sound arrived (ms)
        self.speech_text_from = 0  # your transcript so far when your current speech started
        self.last_turn = None
        # You were still talking when Penny's audio started: until a real quiet spell, what you go on
        # saying belongs to that overlap and has no clean timing (capture thread only).
        self.overlap_carry = False
        self.speech_overlap = False
        self.masked_at = 0
        self.turns = []
        self.text = {"you": [], "ai": []}
        self.reply_text_start = 0
        self.arrivals = {"you": deque(maxlen=200), "ai": deque(maxlen=200)}
        self.delegations = {}
        self.delegation_starts = deque(maxlen=50)  # ms
        self.audio_bytes_in = 0
        self.last_sound_at = 0  # when reply audio with sound last arrived
        self.apps = {}  # what open_app can open: name on the TV -> app id
        self.ending_at = 0  # you said goodbye: end once Penny's goodbye has played
        # Tools run one at a time on one thread, in order (they press keys on the same TV). A newer request
        # (delegation) cancels what an older one was still doing, between key presses.
        self.tool_calls = Queue.Queue()
        self.seen_calls = set()
        self.current_delegation = None
        self.screen = webui.Screen()
        self.delta_trace = [] if "--trace" in sys.argv else None  # (ms, samples, dB) per output audio delta

        mic = find_mic()
        if not mic:
            raise SystemExit("The USB microphone isn't connected (no alsa_input.usb-* source).")
        self.audio = Audio(mic, self.on_mic_frame, rate=RATE, loop_extra_ms=LOOP_EXTRA_MS,
                           record_prefix="/tmp/live-%d" % int(time.time()) if record else None)
        self.audio.on_reply_start = self.on_reply_start
        self.audio.on_output_level = self.on_output_level
        self.levels = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.mic_frames = 0
        self.ws = None

    # ---------- setup and teardown ----------

    def mark(self, name):
        self.marks[name] = rounded(pulse.now_ms() - self.started_at)

    def connect(self):
        self.audio.start()
        self.mark("audioReady")
        self.ws = websocket.create_connection(
            URL,
            header=["Authorization: Bearer %s" % API_KEY],
            timeout=10,
            enable_multithread=True,  # sender, receiver and main thread all write
            skip_utf8_validation=True,
            suppress_origin=True,  # with an Origin header OpenAI treats us as a browser and refuses the key (403)
            sockopt=((socket.IPPROTO_TCP, socket.TCP_NODELAY, 1),),
        )
        self.mark("connected")
        self.ws.settimeout(1.0)  # lets the receiver notice shutdown
        self.apps = tvapps.list_apps()
        self.send({"type": "session.start", "event_id": "start", "session": session_config(self.apps)})
        for target in (self.receive_loop, self.send_loop, self.tool_loop):
            thread = threading.Thread(target=target, name=target.__name__)
            thread.daemon = True
            thread.start()

    def send(self, event):
        try:
            self.ws.send(json.dumps(event))
        except (websocket.WebSocketException, socket.error) as error:
            self.stop("Connection lost while sending: %s" % error)

    def stop(self, reason):
        if self.stopping:
            return
        self.stopping = reason
        print("\n[%s]" % reason)
        if self.ready and self.ws and self.ws.connected:
            self.send({"type": "session.close"})
        else:
            self.closed.set()

    def finish(self):
        self.closed.wait(CLOSE_TIMEOUT_S)
        final = self.closed.is_set() and self.ready
        if self.ws:
            try:
                self.ws.close(timeout=1)
            except (websocket.WebSocketException, socket.error):
                pass
        self.audio.stop()
        self.screen.close()
        with self.send_ready:
            self.send_ready.notify()
        gaps = sorted(t["e2eMs"] for t in self.turns if t.get("e2eMs") is not None)
        entry = {
            "type": "session_end",
            "sessionId": self.session_id,
            "reason": self.stopping,
            "durationS": rounded((pulse.now_ms() - self.started_at) / 1000, 1),
            "turns": self.turn_count,
            "medianE2eMs": gaps[len(gaps) // 2] if gaps else None,
            "billedSeconds": self.usage_seconds,
            "finalUsageConfirmed": final,
            "underruns": self.audio.underruns,
            "underrunMs": rounded(self.audio.underrun_ms),
            "jitterMs": self.audio.jitter_ms,
            "trimmedMs": self.audio.trimmed_ms,
            "paddedMs": self.audio.padded_ms,
            "droppedReplyMs": rounded(self.audio.dropped_ms),
            "droppedMicMs": rounded(self.dropped_send_ms),
            "refJumps": self.audio.ref_jumps,
            "refSlips": self.audio.ref_slips,
            "playbackLatencyMs": rounded(self.audio.playback_latency_ms, 1),
        }
        log(entry)
        if self.delta_trace is not None:
            with open("/tmp/live-deltas.json", "w") as f:
                json.dump(self.delta_trace, f)
        print("Session ended: %d turns, median %s ms from your last word to hearing the reply, %s s billed%s"
              % (self.turn_count, entry["medianE2eMs"], self.usage_seconds,
                 "" if final else " (final usage not confirmed)"))

    # ---------- mic -> OpenAI ----------

    def send_level(self, who, value):
        try:
            self.levels.sendto(b'{"level":{"%s":%.4f}}' % (who.encode(), value), ("127.0.0.1", LEVELS_PORT))
        except socket.error:
            pass

    def on_output_level(self, value):
        # Playback thread: the AI's voice as it's heard.
        self.send_level("ai", value)

    def on_mic_frame(self, clean, at, raw):
        # Capture thread: keep this quick.
        db = level_db(clean)
        self.mic_frames += 1
        # While Penny's voice may be echoing into the mic, nothing heard counts as yours: the echo
        # canceller removes only part of it. (OpenAI gets the raw mic regardless and handles interruptions.)
        masked = self.audio.echo_possible(at)
        if self.mic_frames % 2 == 0:  # your voice, 50 times a second
            self.send_level("you", 0.0 if masked else 10 ** (db / 20.0))
        if masked:
            self.masked_at = at
            if self.voice.mask():
                # Penny started while your turn was ending: it ended at your last voiced frame
                # (a guess if you were still talking then, so flagged).
                overlap = self.speech_overlap or at - self.voice.last_voice_at < OVERLAP_MS
                self.overlap_carry = self.overlap_carry or overlap
                self.on_speech_end(self.voice.last_voice_at, self.voice.started_at, overlap)
        else:
            event = self.voice.update(db, at)
            if event == "start":
                self.speech_overlap = self.overlap_carry
                self.on_speech_start()
            elif event == "end":
                self.on_speech_end(self.voice.last_voice_at, self.voice.started_at, self.speech_overlap)
                self.speech_overlap = False
            elif not self.voice.speaking and at - max(self.masked_at, self.voice.last_voice_at or 0) >= TURN_END_SILENCE_MS:
                self.overlap_carry = False
        if not self.ready or self.stopping:
            return
        with self.send_ready:
            self.send_queue.append(raw if SEND_RAW_MIC else clean)
            if len(self.send_queue) * 10 > MAX_SEND_BACKLOG_MS:
                self.send_queue.popleft()
                self.dropped_send_ms += 10
            if len(self.send_queue) >= SEND_EVERY_FRAMES:
                self.send_ready.notify()

    def send_loop(self):
        last_ping = time.time()
        while not self.closed.is_set():
            with self.send_ready:
                while len(self.send_queue) < SEND_EVERY_FRAMES and not self.closed.is_set():
                    self.send_ready.wait(0.5)
                    if time.time() - last_ping > PING_EVERY_S:
                        break
                frames = list(self.send_queue)
                self.send_queue.clear()
            if time.time() - last_ping > PING_EVERY_S:
                last_ping = time.time()
                try:
                    self.ws.ping()
                except (websocket.WebSocketException, socket.error):
                    pass
            if frames and not self.stopping:
                self.send({"type": "session.input_audio.append", "audio": base64.b64encode(b"".join(frames)).decode()})

    # ---------- OpenAI -> speakers ----------

    def receive_loop(self):
        while not self.closed.is_set():
            try:
                message = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                if time.time() - self.last_server_event > SILENT_SERVER_S:
                    self.stop("No events from OpenAI for %d s" % SILENT_SERVER_S)
                    self.closed.set()
                continue
            except (websocket.WebSocketException, socket.error) as error:
                if not self.stopping:
                    self.stop("Connection closed: %s" % error)
                self.closed.set()
                return
            if not message:
                continue
            self.last_server_event = time.time()
            try:
                event = json.loads(message)
            except ValueError:
                continue
            self.on_event(event)

    def on_event(self, event):
        kind = event.get("type")
        if kind == "session.output_audio.delta":
            pcm = base64.b64decode(event.get("delta", ""))
            self.audio_bytes_in += len(pcm)
            if self.delta_trace is not None:
                self.delta_trace.append((rounded(pulse.now_ms() - self.started_at), len(pcm) // 2, rounded(level_db(pcm), 1)))
            offset = first_sound_ms(pcm, RATE)
            if offset is not None:
                # When reply sound arrived, counting its place in the chunk.
                self.sound_arrivals.append(pulse.now_ms() + offset)
                self.last_sound_at = self.last_activity = time.time()
            self.audio.play(pcm)
        elif kind == "session.started":
            self.ready = True
            session = event.get("session") or {}
            self.session_id = session.get("id")
            self.expires_at = session.get("expires_at")
            self.mark("sessionStarted")
            log({"type": "session_start", "sessionId": self.session_id, "model": LIVE_MODEL, "startupMs": self.marks,
                 "playbackLatencyMs": rounded(self.audio.playback_latency_ms, 1), "loopExtraMs": LOOP_EXTRA_MS})
            print("Listening. Say something (Ctrl-C to end).  [started in %d ms]" % self.marks["sessionStarted"])
        elif kind in ("session.input_transcript.delta", "session.output_transcript.delta"):
            who = "you" if kind == "session.input_transcript.delta" else "ai"
            delta = event.get("delta", "")
            self.arrivals[who].append((pulse.now_ms(), event.get("start_ms"), event.get("end_ms")))
            self.text[who].append(delta)
            self.caption(who, delta)
        elif kind == "session.delegation.created":
            delegation = event.get("delegation") or {}
            self.delegation_starts.append(pulse.now_ms())
            self.current_delegation = delegation.get("id")
            self.delegations[delegation.get("id")] = {
                "at": time.time(), "createdAt": time.time(), "searched": False, "awaitingTool": False,
                "sinceSpeechEndMs": rounded(pulse.now_ms() - self.voice.last_voice_at) if self.voice.last_voice_at else None,
            }
            self.note("looking that up")
        elif kind == "response.event":
            self.on_backend_event(event.get("delegation_id"), event.get("event") or {})
        elif kind == "session.usage.updated":
            self.usage_seconds = (event.get("usage") or {}).get("seconds")  # cumulative
        elif kind == "session.closed":
            usage = event.get("usage") or {}
            if usage.get("seconds") is not None:
                self.usage_seconds = usage.get("seconds")
            if not self.stopping:
                self.stopping = "Session ended by OpenAI"
                print("\n[%s]" % self.stopping)
            self.closed.set()
        elif kind == "error":
            error = event.get("error") or {}
            self.errors += 1
            self.note("error %s: %s" % (error.get("code"), error.get("message")))
            log({"type": "error", "sessionId": self.session_id, "code": error.get("code"),
                 "message": error.get("message"), "clientEventId": error.get("client_event_id")})

    def on_backend_event(self, delegation_id, event):
        kind = event.get("type")
        work = self.delegations.get(delegation_id)
        if kind in ("response.web_search_call.in_progress", "response.web_search_call.searching"):
            if work:
                work["searched"] = True
                work["at"] = time.time()
        elif kind == "response.output_item.done" and (event.get("item") or {}).get("type") == "function_call":
            # A tool to run here on the TV, on the tool thread so the replies keep flowing.
            if work:
                work["awaitingTool"], work["at"] = True, time.time()
            self.tool_calls.put((delegation_id, event["item"]))
        elif kind == "response.completed":
            if work and work["awaitingTool"]:
                # This response ended in a tool call: the work goes on once its result is in.
                work["awaitingTool"], work["at"] = False, time.time()
            else:
                self.finish_delegation(delegation_id, "completed")
        elif kind in ("response.failed", "response.incomplete"):
            response = event.get("response") or {}
            reason = ((response.get("error") or {}).get("message")
                      or (response.get("incomplete_details") or {}).get("reason") or "no details")
            self.finish_delegation(delegation_id, "failed" if kind == "response.failed" else "incomplete", reason)
            self.note("lookup %s: %s" % ("failed" if kind == "response.failed" else "stopped early", reason))

    def tool_loop(self):
        while not self.closed.is_set():
            try:
                delegation_id, call = self.tool_calls.get(timeout=0.5)
            except Queue.Empty:
                continue
            if call.get("call_id") in self.seen_calls:
                continue  # the same call again: it already ran
            self.seen_calls.add(call.get("call_id"))
            self.run_tool(delegation_id, call)

    def run_tool(self, delegation_id, call):
        started = time.time()
        name = call.get("name")
        try:
            args = json.loads(call.get("arguments") or "{}")
        except ValueError:
            args = {}
        cancelled = lambda: bool(self.stopping) or delegation_id != self.current_delegation  # noqa: E731
        result, error, app, screen = {"ok": True}, None, None, None
        try:
            if name == "end_conversation":
                self.ending_at = time.time()
                self.note("you said goodbye: ending after Penny's")
            elif name == "open_app":
                app = args.get("app")
                label = app.encode("utf-8") if isinstance(app, type(u"")) else str(app)
                error = "%s isn't on this TV" % label if app not in self.apps else tvapps.open_app(self.apps[app])
                result["opened"] = app
                self.note("opened %s" % label if error is None else "couldn't open %s: %s" % (label, error))
            elif name in ("read_screen", "move", "choose"):
                if cancelled():
                    raise webui.Refused("Cancelled: a newer request replaced this one.")
                if name == "read_screen":
                    screen = self.screen.snapshot()
                elif name == "move":
                    direction = args.get("direction")
                    if direction not in ("left", "right", "up", "down"):
                        raise webui.Refused("Unknown direction %r." % direction)
                    count = max(1, min(10, int(args.get("count") or 1)))
                    screen = self.screen.move(direction, count, cancelled)
                else:
                    screen = self.screen.choose(args.get("snapshot"), args.get("item"), cancelled)
                result["screen"] = webui.describe(screen)
                self.note("%s: %s, %d controls%s" % (name, screen["screen"], len(screen["controls"]),
                                                    ", chose %s" % screen["chose"] if "chose" in screen else ""))
            else:
                error = "unknown tool %s" % name
        except webui.Refused as refusal:
            error = refusal.args[0]
            self.note("%s refused: %s" % (name, error))
        except CdpError as failure:
            error = "Couldn't reach the app: %s" % failure  # not retried: a key press may already have happened
            self.note("%s failed: %s" % (name, failure))
        except Exception as failure:  # the backend is waiting for an answer, and this thread must go on
            error = "Internal error: %s" % failure
            self.note("%s crashed: %r" % (name, failure))
        # The result, then a nudge: the backend only carries on after response.create.
        self.send({"type": "response.item.create", "item": {
            "type": "function_call_output", "call_id": call.get("call_id"),
            "output": json.dumps(result if error is None else {"ok": False, "error": error})}})
        self.send({"type": "response.create"})
        log({"type": "tool", "sessionId": self.session_id, "name": name, "app": app, "error": error,
             "screen": screen and screen["screen"], "controls": screen and len(screen["controls"]),
             "ms": rounded((time.time() - started) * 1000)})

    def finish_delegation(self, delegation_id, status, reason=None):
        work = self.delegations.pop(delegation_id, None)
        if not work:
            return
        log({"type": "delegation", "sessionId": self.session_id, "status": status,
             "ms": rounded((time.time() - work["createdAt"]) * 1000),
             "sinceSpeechEndMs": work["sinceSpeechEndMs"], "searched": work["searched"], "reason": reason})

    # ---------- turns and latency ----------

    def on_speech_start(self):
        with self.turn_lock:
            self.speech_text_from = len(self.text["you"])
            if self.pending_turn:
                self.pending_turn["resumed"] = True  # you carried on: no reply to its old end
            elif self.last_turn is not None and "textTo" not in self.last_turn:
                self.last_turn["textTo"] = self.speech_text_from  # what you say now belongs to the next turn

    def on_speech_end(self, ended_at, started_at, overlap=False):
        with self.turn_lock:
            turn = self.pending_turn
            if turn:
                # You paused and carried on before any reply: same turn, later end.
                turn["endAt"] = ended_at
                turn["resumed"] = False
                turn["overlap"] = turn["overlap"] or overlap
            elif any(started_at <= at < ended_at for _, at in self.reply_starts):
                # Reply audio started while you were talking: there's no clean reply onset to measure.
                return
            else:
                self.pending_turn = {"startAt": started_at, "endAt": ended_at, "textFrom": self.speech_text_from,
                                     "replyTextFrom": len(self.text["ai"]), "pipeline": self.pipeline_snapshot(),
                                     "overlap": overlap}
            self.finish_turn()

    def on_reply_start(self, heard_at, started_at):
        """Playback thread: a stretch of reply audio just started."""
        with self.turn_lock:
            self.reply_starts.append((heard_at, started_at))
            self.finish_turn()

    def finish_turn(self):
        # With turn_lock held. A turn's reply is the first stretch of reply audio heard after it ended;
        # either may be known first (the reply can start before your speech's end is detected).
        turn = self.pending_turn
        if not turn or turn.get("resumed"):
            return
        reply = next((r for r in self.reply_starts if r[0] >= turn["endAt"]), None)
        if not reply:
            return
        self.pending_turn = None
        self.turn_count += 1
        first_audio = next((at for at in self.sound_arrivals if turn["endAt"] <= at <= reply[1]), None)
        turn.update({"turn": self.turn_count, "heardAt": reply[0], "playStartAt": reply[1], "firstAudioAt": first_audio})
        self.last_turn = turn
        # Transcripts trail the audio: write the entry a moment later.
        timer = threading.Timer(2.5, self.log_turn, [turn])
        timer.daemon = True
        timer.start()

    def log_turn(self, turn):
        end = turn["endAt"]
        first_audio = turn.get("firstAudioAt")
        # Lookups often start after a spoken acknowledgement, so look a little past the reply onset.
        delegated = any(end <= at <= turn["heardAt"] + 2500 for at in self.delegation_starts)
        reply = next((a for a in self.arrivals["ai"] if a[0] >= end), None)
        entry = {
            "type": "turn",
            "sessionId": self.session_id,
            "turn": turn["turn"],
            "atS": rounded((end - self.started_at) / 1000, 1),
            # Your last voiced 10 ms frame -> the reply's first sound back at the mic
            # (both on the mic's timeline, so the capture delay cancels out).
            "e2eMs": rounded(turn["heardAt"] - end),
            # The pieces:
            "firstAudioMs": rounded(first_audio - end) if first_audio else None,  # OpenAI + network
            "cushionMs": rounded(turn["playStartAt"] - first_audio) if first_audio else None,  # our jitter buffer
            "playbackMs": rounded(self.audio.playback_latency_ms),  # PulseAudio buffer (reported)
            "loopExtraMs": LOOP_EXTRA_MS,  # LG sound processing + air + mic (calibrated)
            "replyTextAfterMs": rounded(reply[0] - end) if reply else None,
            "speechMs": rounded(end - turn["startAt"]) if turn.get("startAt") else None,
            "delegated": delegated,
            "overlap": turn["overlap"],  # you may still have been talking when the reply started
            "userText": "".join(self.text["you"][turn["textFrom"]:turn.get("textTo")]).strip()[-200:],
            "replyText": "".join(self.text["ai"][turn["replyTextFrom"]:]).strip()[:160],
        }
        entry.update(turn["pipeline"])
        if turn["overlap"]:
            # Your speech ran into the reply: its end is a guess, so the timings mean nothing.
            entry.update({"e2eMs": None, "firstAudioMs": None, "cushionMs": None, "replyTextAfterMs": None})
        self.turns.append(entry)
        log(entry)
        print("\n  [turn %d: heard after %s ms = OpenAI+network %s + cushion %s + playback %s + speaker/mic %s]"
              % (entry["turn"], entry["e2eMs"], entry["firstAudioMs"], entry["cushionMs"], entry["playbackMs"],
                 entry["loopExtraMs"]))

    def pipeline_snapshot(self):
        return {"queuedReplyMs": rounded(self.audio.queued_ms()), "underruns": self.audio.underruns,
                "sendBacklogMs": len(self.send_queue) * 10}

    # ---------- console ----------

    def caption(self, who, text):
        if getattr(self, "_caption_who", None) != who:
            self._caption_who = who
            sys.stdout.write("\n%s: " % ("You" if who == "you" else "AI "))
        sys.stdout.write(text.encode("utf-8") if isinstance(text, type(u"")) else text)
        sys.stdout.flush()

    def note(self, text):
        self._caption_who = None
        if isinstance(text, type(u"")):
            text = text.encode("utf-8")
        sys.stdout.write("\n  (%s)" % text)
        sys.stdout.flush()

    # ---------- limits ----------

    def watch(self):
        while not self.closed.is_set():
            self.closed.wait(1.0)
            now = time.time()
            if not self.ready:
                if pulse.now_ms() - self.started_at > START_TIMEOUT_S * 1000:
                    self.stop("The session didn't start")
                    self.closed.set()
                continue
            for delegation_id, work in list(self.delegations.items()):
                if now - work["at"] > STALE_DELEGATION_S:
                    self.finish_delegation(delegation_id, "no_result")
            if self.audio.speaking or self.delegations:
                self.last_activity = now
            # You said goodbye: end once Penny's goodbye has played (she may have said it before the call).
            said = self.last_sound_at > self.ending_at
            if self.ending_at and not self.audio.speaking and (said and now - self.last_sound_at > 1.5 or now - self.ending_at > 8):
                self.stop("You said goodbye")
            elif now - self.last_activity > IDLE_TIMEOUT_S:
                self.stop("Stopped after 2 minutes without Penny talking")
            elif pulse.now_ms() - self.started_at > MAX_SESSION_S * 1000:
                self.stop("Stopped at the 30-minute session limit")
            elif self.expires_at and now > self.expires_at - 5:
                self.stop("Session expired")


def main():
    if not API_KEY:
        raise SystemExit("Put OPENAI_API_KEY in %s" % os.path.join(HERE, ".env"))
    conversation = Conversation(record="--record" in sys.argv)

    def on_signal(signum, frame):
        conversation.stop("Stopped")

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    try:
        conversation.connect()
    except Exception as error:
        conversation.stopping = "Could not connect: %s" % error
        print(conversation.stopping)
        conversation.closed.set()
    else:
        conversation.watch()
    conversation.finish()


if __name__ == "__main__":
    main()
