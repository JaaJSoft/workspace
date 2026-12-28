'use strict';

const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

const { audioLevelOf } = loadScript('workspace/calls/ui/static/calls/ui/js/audio_level.js');

// An audio context whose analyser hears `wave`, sample by sample.
function hearing(wave) {
  const connections = [];
  const analyser = {
    getFloatTimeDomainData: (samples) => samples.forEach((_value, index) => { samples[index] = wave(index); }),
  };
  return {
    connections,
    createAnalyser: () => analyser,
    createMediaStreamSource: (stream) => ({ connect: (node) => connections.push([stream, node === analyser]) }),
  };
}

test('silence is nothing, and the loudest there is one', () => {
  assert.equal(audioLevelOf(hearing(() => 0), 'stream')(), 0);
  assert.ok(Math.abs(audioLevelOf(hearing((index) => (index % 2 ? 1 : -1)), 'stream')() - 1) < 1e-6);
});

test('a voice is in between, read again at each call', () => {
  let volume = 0.1;
  const level = audioLevelOf(hearing((index) => (index % 2 ? volume : -volume)), 'stream');
  assert.ok(Math.abs(level() - 0.1) < 1e-6);

  volume = 0.5;
  assert.ok(Math.abs(level() - 0.5) < 1e-6);
});

test('the stream is listened to, not played', () => {
  const context = hearing(() => 0);
  audioLevelOf(context, 'stream');
  assert.deepStrictEqual(context.connections, [['stream', true]]);
});
