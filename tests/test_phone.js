'use strict';
var assert = require('assert'), fs = require('fs'), vm = require('vm');
var context = {}; vm.createContext(context);
vm.runInContext(fs.readFileSync('app/phone-tracker.js', 'utf8'), context);
var PhoneTracker = context.PhoneTracker;
function packet(seq, capture, extra) {
  return Object.assign({v:1,type:'phone_pose',session:'a',revision:1,seq:seq,captureTime:capture,sendTime:capture+0.01,
    eye:[0,0.74,1.91],velocity:[1,0,0],tracking:'normal',reason:'none',calibration:'valid',markerVisible:false}, extra);
}
var p = new PhoneTracker([0,0,2]);
assert(p.receive(packet(1, 109.98), 10));
var ping = p.ping(10);
p.pong({session:'a',id:ping.id,b1:10,p2:110.002,p3:110.003},10.005);
assert(Math.abs(p.offset-100)<1e-9); assert(Math.abs(p.rtt-0.004)<1e-9);
assert(Math.abs(p.current(10.01,50,true)[0]-0.06)<1e-9); // bound at 60ms
var held=p.shown.slice();
assert.deepStrictEqual(p.current(10.2,50,true),held); // hold displayed, NOT raw
assert(!p.receive(packet(1,110.1),10.2));
p.receive(packet(3,110.2,{type:'phone_status',tracking:'limited',reason:'relocalizing',calibration:'invalid',revision:2}),10.21);
assert.deepStrictEqual(p.current(10.22,50,true),held); assert.strictEqual(p.gaps,1);
assert(!p.receive(packet(4,110.22,{revision:1}),10.23));
p.receive(packet(5,110.24,{revision:3}),10.25);
assert.strictEqual(p.current(10.26,50,false)[0],0); // prediction-off measurement mode
p.receive(packet(1,210.3,{session:'b',revision:1}),10.3);
assert.strictEqual(p.offset,null); assert.strictEqual(p.pose.session,'b');
assert(!p.receive(packet(100,110.3),10.31)); // retired session cannot revive
assert.deepStrictEqual(p.current(10.32,50,true),p.shown);
console.log('phone clock, stale hold, status, ordering, revisions, sessions and prediction tests passed');
