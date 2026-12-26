'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const { playCallCue } = loadScript('workspace/calls/ui/static/calls/ui/js/sounds.js');

// The tones a cue plays from the third second on: [hertz, start, end].
function tonesOf(name) {
  const tones = [];
  const node = (extra) => Object.assign({ connect: (next) => next }, extra);
  playCallCue({
    currentTime: 3,
    destination: node(),
    createGain: () => node({ gain: { setValueAtTime() {}, linearRampToValueAtTime() {} } }),
    createOscillator: () => {
      const tone = [];
      tones.push(tone);
      return node({
        frequency: { set value(hertz) { tone[0] = hertz; } },
        start: (at) => { tone[1] = at; },
        stop: (at) => { tone[2] = at; },
      });
    },
  }, name);
  return tones;
}

test('coming in rises and leaving falls, one tone after the other', () => {
  const [low, high] = tonesOf('join');
  assert.ok(low[0] < high[0]);
  assert.equal(low[1], 3);
  assert.equal(low[2], high[1]);

  const [first, last] = tonesOf('leave');
  assert.ok(first[0] > last[0]);
});

test('every cue of a call is heard, and short', () => {
  for (const name of ['join', 'leave', 'peerJoin', 'peerLeave', 'mute', 'unmute']) {
    const tones = tonesOf(name);
    assert.ok(tones.length >= 1, name);
    assert.ok(tones.at(-1)[2] - 3 < 0.3, name);
  }
});

test('turning the microphone on sounds higher than turning it off', () => {
  assert.ok(tonesOf('unmute')[0][0] > tonesOf('mute')[0][0]);
});
