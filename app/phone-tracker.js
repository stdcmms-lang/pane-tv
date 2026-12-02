/* ES5 / Chromium 68. All wire clocks are seconds; performance.now() is converted here. */
"use strict";
function PhoneTracker(initialEye) {
  this.shown = initialEye.slice(); this.raw = initialEye.slice(); this.pose = null;
  this.session = null; this.revision = -1; this.seq = -1; this.retired = [];
  this.latest = null; this.receivedAt = 0; this.count = 0; this.gaps = 0;
  this.offset = null; this.rtt = null; this.samples = []; this.pending = {};
  this.lastPing = -10; this.pingID = 0; this.age = null; this.horizon = 0;
}
PhoneTracker.prototype.receive = function (p, now) {
  if (p.v !== 1 || typeof p.session !== "string" || this.retired.indexOf(p.session) >= 0) return false;
  if (p.type !== "phone_pose" && p.type !== "phone_status") return false;
  if (this.session !== p.session) {
    if (this.session) this.retired.push(this.session);
    this.retired = this.retired.slice(-16); this.session = p.session; this.seq = -1;
    this.revision = -1; this.pose = null; this.offset = null; this.rtt = null;
    this.pending = {}; this.samples = []; this.lastPing = -10; this.gaps = 0;
  }
  if (p.seq <= this.seq || p.revision < this.revision) return false;
  if (this.seq >= 0) this.gaps += Math.max(0, p.seq - this.seq - 1);
  if (p.revision !== this.revision) this.pose = null;
  this.seq = p.seq; this.revision = p.revision; this.latest = p; this.receivedAt = now; this.count++;
  if (p.type === "phone_pose" && p.tracking === "normal" && p.calibration === "valid" &&
      p.eye && p.velocity && p.eye.length === 3 && p.velocity.length === 3 &&
      p.eye.concat(p.velocity).every(function (v) { return typeof v === "number" && isFinite(v); }) &&
      p.eye[2] >= 0.1) {
    this.pose = p; this.raw = p.eye.slice();
  } else this.pose = null;
  return true;
};
PhoneTracker.prototype.ping = function (now) {
  if (!this.session || now - this.lastPing < (this.samples.length < 5 ? 1 : 5)) return null;
  this.lastPing = now;
  var self = this;
  Object.keys(this.pending).forEach(function (id) { if (now - self.pending[id] > 5) delete self.pending[id]; });
  var id = String(++this.pingID); this.pending[id] = now;
  return { type: "phone_ping", v: 1, session: this.session, id: id, b1: now };
};
PhoneTracker.prototype.pong = function (p, now) {
  if (p.session !== this.session || this.pending[p.id] !== p.b1) return;
  delete this.pending[p.id];
  var rtt = (now - p.b1) - (p.p3 - p.p2);
  var offset = ((p.p2 - p.b1) + (p.p3 - now)) / 2;
  if (!isFinite(rtt) || !isFinite(offset) || rtt < 0 || rtt > 0.25) return;
  this.samples = this.samples.filter(function (s) { return now - s.at < 30; });
  this.samples.push({ rtt: rtt, offset: offset, at: now });
  this.samples.sort(function (a, b) { return a.rtt - b.rtt; });
  this.samples = this.samples.slice(0, 16);
  this.offset = this.samples[0].offset; this.rtt = this.samples[0].rtt;
};
PhoneTracker.prototype.current = function (now, leadMs, prediction) {
  this.horizon = 0;
  var p = this.pose;
  this.age = this.latest && this.offset !== null ? now - (this.latest.captureTime - this.offset) : null;
  // A clock older than 30 seconds is no longer safe for extrapolation.
  var synced = this.samples.some(function (s) { return now - s.at < 30; });
  if (!p || !synced || this.age === null || this.age < -0.02 || this.age > 0.1 || now - this.receivedAt > 0.1) return this.shown;
  this.horizon = prediction ? Math.max(0, Math.min(0.06, this.age + leadMs / 1000)) : 0;
  var h = this.horizon;
  var next = p.eye.map(function (v, i) { return v + p.velocity[i] * h; });
  if (next[2] >= 0.1) this.shown = next;
  return this.shown; // Hold the last DISPLAYED point on stale/status packets, never snap to raw.
};
PhoneTracker.prototype.resetView = function (eye) { this.shown = eye.slice(); this.pose = null; };
PhoneTracker.prototype.diagnostics = function (now, rate) {
  var p = this.latest || {};
  return (now - this.receivedAt > 3 ? "PHONE LOST / " : "") + (p.tracking || "waiting") + "/" + (p.reason || "no packets") +
    "  calibration " + (p.calibration || "invalid") + " rev " + this.revision + " marker " + !!p.markerVisible +
    (p.calibReason ? "  view " + ((p.calibStep || 0) + 1) + "/3 " + Math.round(100 * (p.calibProgress || 0)) + "% " +
      p.calibReason + " (marker " + Math.round(100 * (p.markerRatio || 0)) + "%)" : "") +
    "\nage " + (this.age === null ? "?" : (this.age * 1000).toFixed(1)) + " ms  horizon " + (this.horizon * 1000).toFixed(1) +
    " ms  received " + rate.toFixed(1) + "/s  seq gaps " + this.gaps +
    "\nclock phone-browser " + (this.offset === null ? "syncing" : (this.offset * 1000).toFixed(1) + " ms") +
    "  RTT " + (this.rtt === null ? "?" : (this.rtt * 1000).toFixed(1) + " ms");
};
