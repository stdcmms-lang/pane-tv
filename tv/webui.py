# Reading and operating web apps on the TV for Penny, through Chromium's DevTools protocol (cdp.py).
#
# Only apps with an adapter below are supported. For each, a small script installed in the page lists
# what's on screen (controls you can move to, and text) and which control has focus, using that app's
# own focus rule. Every input goes through a gate: the screen must be one we recognise, and choosing
# (OK) is only allowed for browse/search/play screens. Sign-in, sign-up, consent, purchase and account
# screens are left to the user.

from __future__ import print_function

import json
import re
import time
import urlparse

import tvapps
from cdp import CdpError, Page, pages

# Foreground app id -> how to find its page, and how it marks focus.
APPS = {
    "hulu": {"name": "Hulu", "host": "lgbbd.app.hulu.com", "path": re.compile(r"^/livingroom/"),
             "focus": "active-element"},
    "com.disney.disneyplus-prod": {"name": "Disney+", "host": "cd-dmgz.bamgrid.com",
                                   "path": re.compile(r"/lg_tv_webos\.html$"), "focus": "active-class"},
}
# Controls whose label suggests an account, consent or money action: never chosen, whatever the screen.
RISKY = re.compile(r"sign ?up|log ?in|sign ?in|subscri|buy|rent|purchase|agree|accept|trial|upgrade|"
                   r"account|password|payment|billing|cancel|settings|profile|parental|delete|remove",
                   re.IGNORECASE)
MAX_CONTROLS, MAX_TEXT = 40, 30
STEP_WAIT_S = 0.8  # how long a key press gets to move the focus
OK_WAIT_S = 1.5  # ... and OK to change the screen
POLL_S = 0.03

# Installed once per page load (window.__penny). Handles (c1, c2, ...) belong to the latest snapshot.
PAGE_SCRIPT = r"""(function(focusMode){
  if (window.__penny && window.__penny.v === 1) return 'ok';
  var P = window.__penny = {v: 1, gen: Math.random().toString(36).slice(2, 8), seq: 0, items: {}, labels: {},
                            target: null, targetLabel: null, focusMode: focusMode};
  var ROLES = /^(button|link|tab|menuitem|option|gridcell|checkbox|switch|searchbox|textbox|combobox)$/;
  function box(el) { var r = el.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]; }
  function opacity(el) { var o = 1; for (var e = el; e && e.nodeType === 1; e = e.parentElement) {
      var s = getComputedStyle(e); if (s.display === 'none' || s.visibility === 'hidden') return 0; o *= +s.opacity; } return o; }
  function exposed(el) {
    var r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom <= 0 || r.right <= 0 || r.top >= innerHeight || r.left >= innerWidth) return false;
    if (opacity(el) < 0.05) return false;
    var x = Math.min(Math.max(r.left + r.width / 2, 0), innerWidth - 1), y = Math.min(Math.max(r.top + r.height / 2, 0), innerHeight - 1);
    var hit = document.elementFromPoint(x, y);  // on top there, not covered by something else
    return !!hit && (hit === el || el.contains(hit) || hit.contains(el));
  }
  function label(el) { return (el.getAttribute('aria-label') || el.innerText || el.getAttribute('title') || el.getAttribute('alt') || '')
      .trim().replace(/\s+/g, ' ').slice(0, 80); }
  function actionable(el) {
    var t = el.tagName; if (t === 'BUTTON' || t === 'A' || t === 'INPUT' || t === 'SELECT' || t === 'TEXTAREA') return true;
    var role = el.getAttribute('role'); if (role && ROLES.test(role)) return true;
    var ti = el.getAttribute('tabindex'); return ti !== null && +ti >= 0;
  }
  function control(el) { for (var e = el; e && e !== document.body; e = e.parentElement) if (actionable(e)) return e; return null; }
  function scope() {  // the topmost open dialog, if any, else the page
    var ds = document.querySelectorAll('[role=dialog],[role=alertdialog],[aria-modal=true]');
    for (var i = ds.length - 1; i >= 0; i--) if (exposed(ds[i])) return {el: ds[i], modal: true};
    return {el: document.body, modal: false};
  }
  function focused(root) {
    if (P.focusMode === 'active-element') {
      var ae = document.activeElement;
      if (!ae || ae === document.body || ae === document.documentElement) return {el: null, source: 'activeElement:none'};
      var c = control(ae); return c && root.contains(c) ? {el: c, source: 'activeElement'} : {el: null, source: 'activeElement:outside'};
    }
    var hits = [].filter.call(root.querySelectorAll('.active'), function (e) { return actionable(e) && exposed(e); });
    return hits.length === 1 ? {el: hits[0], source: 'active-class'} : {el: null, source: 'active-class:' + hits.length};
  }
  P.snapshot = function (maxControls, maxText) {
    var sc = scope(), all = sc.el.querySelectorAll('*'), controls = [], texts = [];
    for (var i = 0; i < all.length; i++) if (actionable(all[i]) && exposed(all[i])) controls.push(all[i]);
    controls = controls.filter(function (c) {  // the outermost control is the one that takes focus
      for (var p = c.parentElement; p; p = p.parentElement) if (controls.indexOf(p) >= 0) return false; return true; });
    var f = focused(sc.el), fb = f.el ? f.el.getBoundingClientRect() : null;
    function centre(el) { var r = el.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }
    var ranked = controls.slice().sort(function (a, b) {  // nearest the focus first, else reading order
      if (fb) { var fa = centre(a), fbb = centre(b), fx = fb.left + fb.width / 2, fy = fb.top + fb.height / 2;
        return Math.hypot(fa[0] - fx, fa[1] - fy) - Math.hypot(fbb[0] - fx, fbb[1] - fy); }
      var ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect(); return ra.top - rb.top || ra.left - rb.left; });
    var kept = ranked.slice(0, maxControls).sort(function (a, b) {
      var ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect(); return Math.round(ra.top - rb.top) || ra.left - rb.left; });
    P.seq += 1; P.items = {}; P.labels = {}; P.target = null;
    var out = [], focusId = null;
    kept.forEach(function (el, n) {
      var id = 'c' + (n + 1); P.items[id] = el; P.labels[id] = label(el);
      if (el === f.el) focusId = id;
      out.push([id, P.labels[id], el.getAttribute('role') || el.tagName.toLowerCase(), box(el),
                !!(el.disabled || el.getAttribute('aria-disabled') === 'true')]);
    });
    for (i = 0; i < all.length && texts.length < maxText + 1; i++) {
      var el = all[i], own = '';
      if (control(el)) continue;
      for (var c = el.firstChild; c; c = c.nextSibling) if (c.nodeType === 3) own += c.nodeValue;
      own = own.trim().replace(/\s+/g, ' ');
      if (own && exposed(el)) texts.push([own.slice(0, 100), Math.round(el.getBoundingClientRect().top)]);
    }
    return JSON.stringify({snap: P.gen + '.' + P.seq, route: location.hash || location.pathname, modal: sc.modal,
      focus: focusId, focusSource: f.source, controls: out, more: controls.length - kept.length,
      text: texts.slice(0, maxText), moreText: texts.length > maxText});
  };
  P.state = function () {  // cheap: what has focus now, and the chosen target
    var sc = scope(), f = focused(sc.el), t = P.target, s = {gen: P.gen, route: location.hash || location.pathname,
      focus: f.el ? {box: box(f.el), label: label(f.el)} : null, focusSource: f.source};
    if (t) s.target = {connected: document.contains(t), exposed: document.contains(t) && exposed(t), box: box(t),
      label: label(t), sameLabel: label(t) === P.targetLabel, disabled: !!(t.disabled || t.getAttribute('aria-disabled') === 'true'),
      focused: !!f.el && (f.el === t || t.contains(f.el) || f.el.contains(t))};
    return JSON.stringify(s);
  };
  P.setTarget = function (snap, id) {
    if (snap !== P.gen + '.' + P.seq) return 'stale';
    var el = P.items[id]; if (!el) return 'missing';
    P.target = el; P.targetLabel = P.labels[id]; return 'ok';
  };
  return 'installed';
})"""


class Refused(Exception):
    """An input the gate doesn't allow, or a state where acting would be a guess. Tell the user why."""


class Screen(object):
    """The supported web app in the foreground and our connection to its page."""

    def __init__(self):
        self.page, self.app_id = None, None
        self.last = None  # the latest reading, which choose() refers to

    def attach(self):
        app_id = tvapps.foreground()
        app = APPS.get(app_id)
        if not app:
            raise Refused("I can't read this app yet (only %s)." % " and ".join(sorted(a["name"] for a in APPS.values())))
        found = [p for p in pages() if self._matches(app, p.get("url", ""))]
        if len(found) != 1:
            raise Refused("%s's page isn't available (%d matches)." % (app["name"], len(found)))
        url = found[0]["webSocketDebuggerUrl"]
        if self.page is None or self.page.ws is None or self.page.ws_url != url:
            if self.page:
                self.page.close()
            if self.page is None or self.page.ws_url != url:
                self.last = None  # a reading of another page means nothing here
            self.page = Page(url)
        self.app_id = app_id
        self.page.evaluate("%s(%s)" % (PAGE_SCRIPT, json.dumps(app["focus"])))
        return app

    @staticmethod
    def _matches(app, url):
        parts = urlparse.urlparse(url)
        return parts.scheme == "https" and parts.hostname == app["host"] and bool(app["path"].search(parts.path))

    def _still_foreground(self):
        if tvapps.foreground() != self.app_id:
            raise Refused("The app on screen changed, so I stopped.")

    def snapshot(self):
        app = self.attach()
        snap = json.loads(self.page.evaluate("window.__penny.snapshot(%d, %d)" % (MAX_CONTROLS, MAX_TEXT)))
        snap["app"] = app["name"]
        snap["screen"], snap["allowed"] = recognise(self.app_id, snap)
        self.last = snap
        return snap

    def _state(self):
        return json.loads(self.page.evaluate("window.__penny.state()"))

    def _press(self, key, cancelled):
        if cancelled():
            raise Refused("Cancelled.")
        self._still_foreground()
        self.page.key(key)

    def _wait_for(self, changed, limit):
        deadline = time.time() + limit
        while time.time() < deadline:
            state = self._state()
            if changed(state):
                return state
            time.sleep(POLL_S)
        return None

    def move(self, direction, count, cancelled):
        snap = self.snapshot()
        if "move" not in snap["allowed"]:
            raise Refused("I don't know this %s screen, so I won't press anything." % snap["app"])
        moved = 0
        for _ in range(count):
            before = self._state()
            self._press(direction, cancelled)
            after = self._wait_for(lambda s: s["focus"] != before["focus"] or s["route"] != before["route"], STEP_WAIT_S)
            if after is None:
                break  # nothing more that way
            moved += 1
        snap = self.snapshot()
        snap["moved"] = moved
        return snap

    def choose(self, snap_id, item, cancelled, max_steps=15):
        self.attach()
        snap = self.last
        if not snap or snap["snap"] != snap_id:
            raise Refused("That isn't the latest screen reading; read the screen again.")
        if "choose" not in snap["allowed"]:
            raise Refused("This looks like %s; please do that yourself on the TV." % snap["screen"])
        control = next((c for c in snap["controls"] if c[0] == item), None)
        if control is None:
            raise Refused("No %s on this screen." % item)
        if RISKY.search(control[1]):
            raise Refused("'%s' looks like an account, consent or purchase step; please do it yourself." % control[1])
        if self.page.evaluate("window.__penny.setTarget(%s, %s)" % (json.dumps(snap_id), json.dumps(item))) != "ok":
            raise Refused("The screen changed since you read it; read it again.")
        seen = set()
        for _ in range(max_steps):
            state = self._state()
            target = state.get("target") or {}
            if not (target.get("connected") and target.get("exposed") and target.get("sameLabel")):
                raise Refused("'%s' disappeared or changed while I was moving to it." % control[1])
            if target["focused"]:
                break
            if state["focus"] is None:
                raise Refused("I can't tell what's focused here, so I stopped.")
            key = (tuple(state["focus"]["box"]), state["route"])
            if key in seen:
                raise Refused("I'm going round in circles and can't reach '%s'." % control[1])
            seen.add(key)
            for direction in toward(state["focus"]["box"], target["box"]):
                self._press(direction, cancelled)
                if self._wait_for(lambda s: s["focus"] != state["focus"], STEP_WAIT_S):
                    break
            else:
                raise Refused("Focus won't move toward '%s'." % control[1])
        else:
            raise Refused("I couldn't reach '%s' in %d steps." % (control[1], max_steps))
        # Everything rechecked right before OK: same page, same item, on screen, enabled, focused.
        state = self._state()
        target = state.get("target") or {}
        if not (state["route"] == snap["route"] and target.get("focused") and target.get("exposed")
                and target.get("sameLabel") and not target.get("disabled")):
            raise Refused("The screen changed just before choosing, so I didn't.")
        self._press("ok", cancelled)
        changed = self._wait_for(lambda s: s["route"] != state["route"] or s["focus"] != state["focus"] or s["gen"] != state["gen"], OK_WAIT_S)
        result = self.snapshot()
        result["chose"] = control[1]
        result["screenChanged"] = changed is not None  # pressed OK is not the same as it having worked
        return result

    def close(self):
        if self.page:
            self.page.close()
            self.page = None


def toward(focus, target):
    """Arrow keys to try, best first, from the focused box toward the target box (x, y, w, h)."""
    fx, fy = focus[0] + focus[2] / 2.0, focus[1] + focus[3] / 2.0
    tx, ty = target[0] + target[2] / 2.0, target[1] + target[3] / 2.0
    dx, dy = tx - fx, ty - fy
    horizontal = ("right" if dx > 0 else "left") if abs(dx) > 1 else None
    vertical = ("down" if dy > 0 else "up") if abs(dy) > 1 else None
    # Overlapping rows count as the same row: move sideways first.
    same_row = abs(dy) < max(focus[3], target[3]) / 2.0
    first, second = (horizontal, vertical) if same_row or abs(dx) > abs(dy) else (vertical, horizontal)
    return [d for d in (first, second) if d]


def recognise(app_id, snap):
    """(what this screen is, which inputs the gate allows). Unknown screens allow nothing."""
    labels = set(c[1].upper() for c in snap["controls"])
    if app_id == "com.disney.disneyplus-prod" and snap["route"].startswith("#onboarding"):
        return "the Disney+ sign-up / log-in screen", ["move"]
    if app_id == "hulu" and {"SIGN UP NOW", "LOG IN"} <= labels:
        return "the Hulu sign-up / log-in screen", ["move"]
    return "an unrecognised %s screen" % APPS[app_id]["name"], []


def describe(snap):
    """What the backend model sees: compact, and nothing beyond what's on screen."""
    out = {"app": snap["app"], "screen": snap["screen"], "allowed": snap["allowed"], "snapshot": snap["snap"],
           "focused": snap["focus"], "dialog": snap["modal"],
           "controls": [{"id": c[0], "label": c[1], "kind": c[2], "at": c[3][:2], "disabled": c[4] or None} for c in snap["controls"]],
           "text": [t[0] for t in snap["text"]]}
    if snap["more"]:
        out["controlsNotListed"] = snap["more"]
    for key in ("moved", "chose", "screenChanged"):
        if key in snap:
            out[key] = snap[key]
    return out
