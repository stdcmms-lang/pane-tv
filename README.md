# Pane TV

An AI assistant and a head-tracked 3D "window", both running on a rooted LG webOS TV.

- **The assistant** listens through a USB mic plugged into the TV, talks to OpenAI GPT-Live from the TV itself, answers through the TV's speakers, and can open apps and move around web apps like the remote does.
- **The window** turns the screen into a window onto a 3D scene: a chrome sphere floating in a meadow that shifts with your head, tracked by a webcam on the TV or by an iPhone. The sphere is the assistant's face: its halo follows the conversation.

The Mac only copies files and starts things over SSH. Tested on one 2020 LG NanoCell TV (webOS 5, Chromium 68, Python 2.7).

## What you need

- A **rooted LG webOS TV** with [Homebrew Channel](https://github.com/webosbrew/webos-homebrew-channel) and root SSH. This project changes almost nothing on the system, but rooting a TV is your own risk.
- **For the assistant:** an OpenAI API key with GPT-Live access, and a USB mic on the TV. A DJI wireless mic's USB receiver works best; a webcam's mic works with weaker echo removal.
- **For head tracking**, either:
  - a USB webcam on top of the TV, with [zig](https://ziglang.org) on the Mac to cross-compile the face tracker; or
  - an iPhone (iOS 17+, ARKit) and Xcode with [XcodeGen](https://github.com/yonaskolb/XcodeGen).
- **On the Mac:** Python 3. Node.js runs the tests; numpy and Pillow are needed only for the analysis tools and to rebuild the scene.

## Quick start

```sh
cp .env.example .env        # set TV_HOST and OPENAI_API_KEY
./tv.sh build               # optional: webcam face tracking (needs zig)
./tv.sh deploy              # copy tv/ to the TV (/home/root/pane-tv)
./tv.sh key                 # copy the assistant's settings, readable only by root on the TV
./tv.sh install-app         # install the "Pane TV" app through Homebrew Channel
./tv.sh app                 # open it: the sphere in the meadow
```

On the remote:

| Key | |
|---|---|
| Yellow | start / end a conversation |
| OK | next view: ball, camera, grid |
| Blue | switch tracking between webcam and phone |
| Up / Down | show / hide the HUD |
| Left / Right | webcam smoothing |
| Red / Green | webcam parallax |

Or skip the app and talk from the terminal, with captions: `./tv.sh talk`. SSH asks for the TV's root password at most once an hour.

## What runs where

- **On the TV** (`/home/root/pane-tv`, from `tv/`): Python scripts for the TV's own Python 2.7, using libraries the TV already has (PulseAudio for the mic and speakers, Speex for echo cancellation, libjpeg-turbo for the webcam).
  - `relay.py` connects the app to the trackers and the assistant.
  - `live.py` is the assistant.
  - `facetrack` is the webcam face tracker.

  The app (`app/`) is installed through Homebrew Channel. Nothing else in the system is changed, except one flag the screen tools need (below). To remove it all, delete the folder and the app, delete `/var/luna/preferences/debug_system_apps`, then restart the web app manager.
- **On the Mac**: `tv.sh` (deploy, start, logs) and `tools/` (packaging, analysis, scene and marker generators).
- **On the iPhone** (optional): the tracker app in `ios/`.

| Command | What it does |
|---|---|
| `./tv.sh deploy` | Copies `tv/` (and facetrack, once built) to the TV and stops the old relay |
| `./tv.sh key` | Copies the assistant's settings in `.env` to the TV |
| `./tv.sh install-app` | Packages `app/` as an IPK and installs it |
| `./tv.sh app [ball\|camera\|grid] [webcam\|phone]` | Starts the relay and opens the app |
| `./tv.sh talk [--record]` | A conversation in the terminal; `--record` also saves the raw mic, echo reference, canceller output and cleaned mic to the TV's `/tmp` |
| `./tv.sh build` | Cross-compiles facetrack (fetches libfacedetection on first run) |
| `./tv.sh run` | facetrack + the older native window renderer (`window.py`, SDL/OpenGL), no app |
| `./tv.sh snapshot` / `track` | What the webcam sees / raw tracking stats for 10 s |
| `./tv.sh ios DEVICE_ID` | Builds, signs and installs the iPhone tracker (`IOS_TEAM` in `.env`) |
| `./tv.sh report` | Fetches the assistant's logs and shows where each turn's latency went |
| `./tv.sh calibrate` | Plays six short sweeps and measures the speaker-to-mic loop |
| `./tv.sh ssh` / `wake` | A shell on the TV / Wake-on-LAN (`TV_MAC` in `.env`) |

## The assistant

### How it works

`live.py` runs five threads:

- **Capture**: reads 10 ms frames from the USB mic and runs them through the echo canceller. It hands them to a queue and never waits on the network. OpenAI gets the raw mic by default, and handles the assistant's own echo and your interruptions itself. The cleaned signal drives our own voice detector (turn timing, idle time, the "you" level the sphere shows). That detector ignores the mic while the assistant's voice may still be echoing (`echo_possible()`: from when reply audio is written until about 350 ms after it has reached the mic), because the canceller only removes part of the echo: with a webcam mic, 12–20 dB, depending on how well the reference got placed.
- **Sender**: sends that queue to GPT-Live every 20 ms as `session.input_audio.append`. If the network stalls, it drops mic audio older than 1 s instead of sending it late.
- **Receiver**: reads GPT-Live events. Output audio goes to the playback queue; captions go to the terminal.
- **Playback**: writes 10 ms frames to the TV speakers (`pcm_output`), paced by the sound card. It writes silence when nothing is queued, so the echo canceller always has a continuous reference.
- **Main**: enforces the limits: 2 minutes without the assistant talking or looking anything up (sound in the room doesn't count, or a show or people chatting would keep a session open), 30 minutes per session, and the session's own expiry.

GPT-Live sends audio continuously, as a 100 ms chunk about every 100 ms, mostly silence. The playback queue works as a jitter buffer. Its low point is kept at about 40 ms, adding or dropping only silent frames to stay there. A gap in the assistant's speech (the queue ran dry and the speech went on) raises the target by 20 ms, and every 20 s of gap-free speech lowers it by 10 ms again, down to 40.

**Echo reference alignment.** The canceller needs the audio that was playing when each mic frame's sound left the speakers, handed to it 30 ms early so the echo falls inside its 150 ms filter. The reference is placed once, from PulseAudio's latency reports when the conversation starts, and then kept by counting samples. The reports drift by about 50 ms over the first seconds while the echo itself stays put, so following them moves the reference the wrong way; it is re-placed only if they disagree by more than 150 ms for a whole second. The first placement can still be off by ~100 ms (seen in one of three cold starts), which leaves less of the filter for the room's echo. On the TV, `python2.7 echotest.py /tmp/speech24k.raw /tmp/echotest` plays a clip and records it, and `tools/echo_report.py` on the Mac shows where the echo landed (envelope lag per 4 s, which should be about +20..+40 ms) and how much was removed.

The mic and the TV speakers run on different clocks. The mic is about 500 ppm slow, which adds up to 0.9 s over a 30-minute session. The echo reference is realigned one sample at a time to follow that drift.

### Its tools

The assistant is called Penny; her prompt is `instructions()` in `tv/live.py`, and the backend model's is `BACKEND_INSTRUCTIONS`. GPT-Live hands tool work to that backend model (delegation), which has these tools:

- **Web search**, run by OpenAI.
- **`open_app`**, run here on the TV (`tv/tvapps.py`). At the start of each conversation `live.py` asks webOS what it can open (the launcher's apps, Live TV, and the HDMI inputs by their labels) and offers exactly those names, so the backend can't ask for an app that isn't there. A call arrives as a nested `response.output_item.done`; `live.py` launches the app with `luna-send`, sends the result as a `function_call_output`, then `response.create` to let the backend carry on. Every call is logged as a `tool` entry in `logs/sessions.jsonl`.
- **`end_conversation`**, run here: when you say goodbye, the assistant says hers and `live.py` ends the session once it has played.
- **Screen tools** `read_screen`, `move`, `choose`, run here (`tv/webui.py`, `tv/cdp.py`): see below.

The conversation carries on after the assistant opens an app. The app then has the remote, so the Yellow key can't end it; say goodbye instead, or it ends after 2 minutes without the assistant talking. The mic hears the show too, and the assistant is told to ignore it.

### Screen tools: web apps like Hulu and Disney+

The assistant can read what's on screen in **web** apps and move around them like the remote, without seeing any video. The TV's web app manager (Chromium 68) serves Chrome's DevTools protocol on port 9998; store apps are only inspectable when `/var/luna/preferences/debug_system_apps` exists (read when the web app manager starts: `systemctl restart webapp-mgr.service`).

> **Security:** with that flag on, the port listens on the whole home network: any device there could attach to a running web app, including signed-in sessions. webOS 5's kernel has no `iptables`, and the port's flags are fixed in the read-only `/etc/systemd/system/scripts/webapp-mgr.sh`. Only turn it on in a network you trust.

- `tv/cdp.py` talks the protocol (commands with deadlines, no retries of key presses). `tv/webui.py` finds the page of the app in front (by app id and exact page address), installs a small script that lists its visible controls and text and which control has focus (Hulu: the browser's focus; Disney+: the one control with the `active` class), and gives the backend model three tools:
  - `read_screen`: the controls (`c1`, `c2`, ... valid for that reading), the focused one, some text, and what this screen allows;
  - `move(direction, count)`: arrow keys, each step confirmed by the focus actually moving (0.2-0.3 s per step; ~0.8 s to find an edge);
  - `choose(snapshot, item)`: moves to the control, rechecks everything, then presses OK.
- **A gate decides every key press.** Only screens the code recognises accept input; `choose` is refused on sign-in, sign-up, consent, purchase and account screens and for controls labelled like that, which the user does themselves. Right now the only recognised screens are the signed-out welcome screens (moving allowed, choosing not); browse, search and play screens get added once the apps are signed in and explored.
- One tool runs at a time (`open_app` too), duplicate calls are dropped, and a newer request cancels an older one between key presses.
- Max (Lightning.js on a canvas) is readable only through its internals and is left for later; Peacock draws only to a canvas. Native apps (YouTube, Netflix, Prime Video, Apple TV) have no page to read.

### Latency

Each turn is logged to `logs/sessions.jsonl` on the TV (`./tv.sh report`). Both ends are timed on the mic's own timeline:

- **e2e**: from your last voiced 10 ms frame to when the reply's first sound gets back to the mic.
- **OpenAI + network**: from your speech end to when the reply's first sound arrives.
- **jitter buffer**: how long that sound waited in our queue.
- **PulseAudio playback**: the buffer PulseAudio reports, about 85–90 ms.
- **LG DSP + air + mic**: the part of the speaker-to-mic loop that PulseAudio doesn't report. It's set by `LOOP_EXTRA_MS` (default 80) and measured with `./tv.sh calibrate`.

### Settings (`.env`, copied to the TV by `./tv.sh key`)

| Setting | Default | |
|---|---|---|
| `OPENAI_API_KEY` | | required; a separate key just for the TV is best, so you can revoke it on its own |
| `OPENAI_LIVE_MODEL` | `gpt-live-1` | |
| `OPENAI_BACKEND_MODEL` | `gpt-5.6-luna` | model for web lookups and tools |
| `OPENAI_BACKEND_SERVICE_TIER` | | e.g. `priority` |
| `VOICE` | `marin` | |
| `LOCATION` | | helps weather and local lookups |
| `LOOP_EXTRA_MS` | `80` | from `./tv.sh calibrate` |
| `MIC_SIGNAL` | `raw` | `clean` sends the echo-cancelled mic (experimental) |

### Things to know

- **The mic hears the whole room.** If people are talking, or a show is playing, GPT-Live hears it and may answer. TV programme audio goes through LG's sound chip, not PulseAudio, so the echo canceller can't remove it. Pause the show while you talk.
- **The mic's input starts muted.** webOS creates the mic's PulseAudio input muted, and `live.py` unmutes it on start.
- **The TV's Python is stripped down.** It has no `logging` module, so `tv/vendor/logging.py` stands in for it. `websocket-client` 0.59.0 (the last release for Python 2) and `six` are vendored there too.
- **No `Origin` header.** The WebSocket must not send one; with it, OpenAI treats the client as a browser and refuses the key (403).
- **Standby.** In standby the TV drops off the network. `./tv.sh talk` wakes it with Wake-on-LAN (set `TV_MAC`), and `./tv.sh wake` does only that.
- **No Signal Power Off.** LG's "No Signal Power Off" switches the TV off 15 minutes after an HDMI input loses its signal; turn it off in Settings → General → Power Saving if that gets in the way.

## The window

The app draws one of three views (OK cycles them): **ball**, the mirror sphere in a meadow; **camera**, what the webcam sees; and **grid**, a diagnostic room. The viewpoint follows your head, from one of two sources (Blue switches; there is no automatic fallback, and the app remembers the last one):

- **webcam**: `facetrack` (C++, libfacedetection, cross-compiled with Zig for the TV's ARMv7 glibc 2.28) finds your face in the webcam and sends it to the relay. Camera field of view and position live in `tv/window.json`; per-camera facetrack options in `tv/cameras.json`.
- **phone**: the iPhone tracker (ARKit) calibrates against a marker shown on the TV, then streams your eye position. Phone mode stops facetrack, uses gain 1 and bypasses webcam smoothing and dead zones.

### Ball view: mirror sphere in a meadow

A chrome sphere floats in front of a real 360° photo (Lilienstein, Poly Haven, CC0; see `third_party/polyhaven-lilienstein`). `tools/make_environment.py` (numpy + Pillow, on the Mac) turns the panorama into `app/environment.js`: a sharp flat image of what the window can show, a 1024 px cube map for the reflections, and the sun's direction from the HDR copy. The panorama is infinitely far away and tilted so that, from `defaultEye` in `tv/window.json`, the horizon crosses the screen at `horizonY`; `tools/environment.json` also picks the panorama column straight ahead (`forwardU`). Rerun the tool after changing either, or after recalibrating `defaultEye`. The assistant's voice level drives the sphere's halo.

### Phone tracking: first run

```sh
./tv.sh deploy && ./tv.sh install-app
./tv.sh app grid phone            # or Blue, or launch params {"view":"grid","source":"phone"}
xcrun devicectl list devices
./tv.sh ios DEVICE_ID             # XcodeGen, signed device build, install (does not launch)
```

`ios` needs your Apple team ID in `.env` (`IOS_TEAM`); the bundle ID is `com.panetv.tracker` unless you set `IOS_BUNDLE_ID`. You can instead run `(cd ios && xcodegen generate)` and build `ios/TVWindowTracker.xcodeproj` in Xcode with your own team.

1. Open Pane TV in **phone** mode, then open Pane TV Tracker on the phone. Allow Camera and Local Network access. Check the editable TV address (UDP 5008) and the TV acknowledgement in the HUD.
2. In **TV / eye offset**, measure camera-to-eye midpoint in the fixed ARKit camera basis. Defaults are `(0, -8, +4)` cm. +X/right and +Y/up refer to device landscapeLeft; +Z is behind the rear-facing camera. UI rotation does not change these coordinates. Settings persist, and so does the last accepted calibration (below).
3. Tap **Recheck calibration**. The TV pauses its scene and shows the shared marker at **1.00 × 0.625 m**, centered on the active screen. **Measure the displayed width with a ruler** and check overscan. Panel dimensions come from `tv/window.json` (`1.43 × 0.80 m` for a 65" panel). At 1920 px wide the marker is about 1342.7 px wide, independent of `renderScale`.
4. Let ARKit see well-lit stationary surroundings. Capture three viewpoints, separated by at least 18 cm, including lateral movement. Hold still for 1.5 s at each. At least 45 observations and 80% inliers are required; translation/rotation outliers and inconsistent viewpoints are rejected. If capture resets, settle at the new location and keep the whole marker visible.
5. Move to a fourth position (>15 cm from previous positions). Check the green projected rectangle against **all four active-screen edges**, then accept. The preview is removed and the screen dims. A live, session-managed screen anchor drives tracking. Recheck after mount movement or suspected drift.
6. In the grid, screen-right motion must increase X, up must increase Y, and approaching the screen must decrease positive Z. Orange/cyan circles compare raw/predicted positions through a fixed diagnostic projection. Set `phonePrediction: false` in `tv/window.json` for initial geometry measurements; then enable prediction and tune `drawToPhotonMs` (default 50).

Backgrounding, an AR interruption/reset, relocalizing, a large camera/anchor jump, or a changed TV geometry/marker invalidates calibration and clears velocity history (the TV switching to its webcam doesn't). The last accepted calibration is saved on the phone with ARKit's map of the room (`calibration.worldmap`, refreshed every 2 minutes while tracking): a new AR session (reopening the app, an interruption) starts from it, and once ARKit recognises the room and the TV has confirmed the same screen size, the TV anchor and calibration are back without the marker. Recheck calibration starts afresh and replaces it. Limited tracking and >100 ms old samples hold the last **displayed** viewpoint. A >3 s phone loss is explicit in the TV HUD; Blue offers manual webcam fallback. A lost calibration connection releases the TV marker after 3 s. Idle prevention and brightness are restored on backgrounding. Only calibration runs a camera preview; the normal HUD publishes at 8 Hz.

A handheld phone can test transport and calibration; the eye offset is meaningful only in a rigid, measured head mount. Accuracy goals, not measured results: static jitter 3–5 mm, error at measured positions <2 cm, motion-to-photon median <70 ms and p95 <100 ms (measure with a second high-speed camera; software timestamps cannot measure panel scanout).

### Protocol v1

The relay listens for one browser at `ws://127.0.0.1:5006`. While that browser is connected it also listens on **0.0.0.0:5008** for a phone. The phone uses one connected unicast UDP socket; replies return to its ephemeral source port. This is a trusted-LAN prototype, with no pairing or encryption. One active phone address owns replies; a different address may take over after 3 s of silence. Fresh sessions retire previous IDs. The assistant sends its voice levels to the relay on UDP 127.0.0.1:5007.

All phone datagrams are UTF-8 JSON, **<1200 bytes**. Every message has `type`, `v:1`, and a random `session` ID. `phone_pose` and `phone_status` additionally carry monotonically increasing `seq`, `revision`, `captureTime`, `sendTime`, `tracking` (`normal|limited|unavailable`), `reason`, `calibration` (`invalid|collecting|verifying|valid`), and boolean `markerVisible`. Time values are **double seconds of phone monotonic uptime**: capture is `ARFrame.timestamp`, send and ping timestamps are `ProcessInfo.systemUptime`.

```json
{"type":"phone_pose","v":1,"session":"UUID","revision":4,"seq":325,"captureTime":12345.100,"sendTime":12345.119,"eye":[0,0.74,1.91],"velocity":[0.1,0,0],"tracking":"normal","reason":"none","calibration":"valid","markerVisible":false}
```

`eye` is unpredicted screen metres; `velocity` is m/s from least-squares timestamped eye history (including rotation of the eye offset). Only valid/normal frames have these fields. A status has neither, including during limited tracking and no-frame/background heartbeats. The pose transform is `inverse(worldFromScreen) * worldFromCamera * [eyeOffsetCamera, 1]`; for the centred upright marker, `worldFromScreen = worldFromImage * Rx(-π/2)`. Anchors are read from each current frame. Calibration changes and measurable live-anchor corrections clear velocity history.

| Direction | Type | Fields / behaviour |
|---|---|---|
| Browser → relay | `source` | `source: webcam\|phone`; facetrack only runs in webcam mode |
| Browser → phone | `phone_config`, `phone_ack` | `source`, `screenW`, `screenH`, `marker: {name,width,height,sha256}`, `revision`; ack also `seq`, `markerShown`; refreshed each second |
| Phone → browser | `calibration_request` | `requestID`, monotonic `controlSeq`, `revision`, `action: show\|hide`; retried every second until acknowledged; show continues as a lease |
| Browser → phone | `calibration_ack` | Same geometry/config fields plus `requestID`, `action`, `shown`; stale control sequence cannot reopen marker |
| Browser → phone | `phone_ping` | `id`, `b1` (browser monotonic seconds) |
| Phone → browser | `phone_pong` | Echo `id`, `b1`; `p2` receive, `p3` send in phone uptime |

The browser computes phone-minus-browser offset `((p2-b1)+(p3-b4))/2` and RTT `(b4-b1)-(p3-p2)`, choosing the lowest RTT within 30 seconds, rejecting RTT >250 ms. Sync refreshes at 1 s initially and 5 s thereafter. It holds until synced, then predicts once: `clamp(now + drawToPhotonMs/1000 - (captureTime-offset), 0, 0.060)`. Samples older than 100 ms, significantly future-dated, stale sync, and degraded status stop prediction without snapping backward. The HUD/log separates sample age, horizon, rate, sequence gaps, clock offset/RTT and render interval p50/p95. Sequence gaps include deliberate relay coalescing as well as UDP loss.

The relay gives all browser messages explicit types: `settings`, `webcam`, `level`, `voice`, `error`, `source` and the phone types above. Preview binary frames start with the explicit ASCII type prefix `camera_preview\n`, followed by the existing half-resolution grayscale pixels. Legacy browser commands `camera on/off`, `voice start/stop`, and `stats ...` remain. Unknown JSON types are ignored. Each UDP wakeup drains available phone traffic (max 256 per turn under a flood), keeps the newest pose, preserves status/control/pong messages, and rejects invalid/nonfinite packets. Unsent poses/previews/levels are replaceable; partially written WebSocket frames are preserved, with a 256 KiB/128-frame pending limit before disconnecting a slow browser. Process lifecycle and preview reads run outside the pose loop.

`tools/marker.json` is the **single physical-width source**. The stdlib PNG generator (`tools/make_marker.py`) writes `app/marker.png`, `app/marker-config.js`, `ios/Tracker/Resources/Marker.json`, and the matching 1.00 m `ScreenMarker.arresourcegroup`. Regenerate and redeploy both ends together; the phone checks identity/hash/size and validates the AR reference image.

## Tests

No TV or phone needed:

```sh
python3 -m unittest discover -s tests -v   # relay: validation, source ownership, coalescing, partial frames, UDP/WebSocket integration
node tests/test_phone.js                   # clock mapping, bounded prediction, stale/degraded holding, ordering
node tests/test_app.js                     # app dispatch, remote keys, marker sizing/pause/order, voice, preview
bash tools/test_pose_math.sh               # the iOS geometry/velocity XCTests, natively on macOS
```

A fake phone, against the TV or a local relay:

```sh
./tv.sh app grid phone
python3 tools/fake_phone.py --host TV_IP --marker --limited-every 10 --drop-every 25
```

Locally: `python3 tv/relay.py`, open `app/index.html#grid&source=phone` in Chrome, then `python3 tools/fake_phone.py --host 127.0.0.1`. The relay waits for an explicit source before starting hardware; keep local testing in phone mode. `--marker` shows the marker for five seconds; Ctrl-C sends hide. The fake source answers clock pings and supplies timestamped sinusoidal positions and analytical velocities.

## Third-party code and assets

- [libfacedetection](https://github.com/ShiqiYu/libfacedetection) (BSD-3-Clause), fetched by `facetrack/build.sh` at a pinned commit.
- libjpeg-turbo 2.0.0 headers (`third_party/libjpeg-turbo-2.0.0`, IJG and BSD-style licences); facetrack uses the TV's own library at run time.
- websocket-client 0.59.0 (LGPL-2.1-or-later) and six 1.16.0 (MIT), unmodified in `tv/vendor` (see its README).
- Lilienstein panorama by Andreas Mischok, [Poly Haven](https://polyhaven.com/a/lilienstein) (CC0), baked into `app/environment.js`.

## Licence

MIT (`LICENSE`), except the third-party code above, which keeps its own licence.
