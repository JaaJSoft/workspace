'use strict';

// The connection test tells what is wrong with a call before there is one:
// each step on its own, and nothing held once it is over.

const { afterEach, beforeEach, mock, test } = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');
const { FakeStream, FakeTrack, settled } = require('./rtc');

beforeEach(() => mock.timers.enable({ apis: ['setTimeout', 'setInterval'] }));
afterEach(() => mock.timers.reset());

// `candidates` are the types of those the browser finds, when it takes the ICE
// servers: it refuses them if `accepts` is false. The server sends a signal back
// unless `relays` is false, and the two ends reach each other unless `connects`
// is.
function build({
  candidates = ['host', 'srflx'], refused = false, accepts = true, relays = true, connects = true,
} = {}) {
  const seen = { microphones: [], meshes: [], signals: [], contexts: [] };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/calls/ui/static/calls/ui/js/diagnostic.js',
  ], {
    crypto: { randomUUID: () => `run ${seen.meshes.length}` },
    AbortController,
    MediaStream: FakeStream,
    setTimeout: (...args) => setTimeout(...args),
    clearTimeout: (...args) => clearTimeout(...args),
    setInterval: (...args) => setInterval(...args),
    clearInterval: (...args) => clearInterval(...args),
    navigator: {
      mediaDevices: {
        getUserMedia: async () => {
          if (refused) throw new Error('denied');
          const microphone = new FakeStream([new FakeTrack('audio')]);
          seen.microphones.push(microphone.getTracks()[0]);
          return microphone;
        },
      },
    },
    AudioContext: class {
      constructor() {
        this.closed = false;
        seen.contexts.push(this);
      }

      close() { this.closed = true; }
    },
    audioLevelOf: () => () => 0.125,
    RTCPeerConnection: class {
      constructor() {
        if (!accepts) throw new Error('refused');
      }

      createDataChannel() {}

      async createOffer() { return {}; }

      async setLocalDescription() {
        for (const type of candidates) this.onicecandidate({ candidate: { type } });
        this.onicecandidate({ candidate: null });
      }

      close() {}
    },
    callsApi: {
      read: async () => [],
      send: async (path, { body }) => {
        seen.signals.push([path, body]);
        if (relays) app.onEcho(body);
      },
    },
    CallMesh: class {
      constructor(options) {
        Object.assign(this, options, { received: [], closed: false });
        seen.meshes.push(this);
      }

      connect(uuid, leads) {
        if (leads) this.send(uuid, 'offer');
      }

      // What the other end sends is announced by its description, whether or
      // not the two ever reach each other.
      receive(uuid, signal) {
        this.received.push(signal);
        this.onStream(uuid, new FakeStream([new FakeTrack('audio')]));
        if (signal === 'offer') this.send(uuid, 'answer');
        else if (connects) seen.meshes.slice(-2).forEach((mesh) => mesh.onConnected(uuid));
      }

      close() { this.closed = true; }
    },
  });
  const app = Object.assign(ctx.callDiagnostic(), {
    $refs: { monitor: { srcObject: null } },
    $root: { showModal: () => { seen.shown = true; } },
  });
  const statuses = () => Array.from(app.steps, ({ status }) => status);
  return { app, seen, statuses };
}

test('a page that reaches everything is told that calls work here', async () => {
  const { app, seen, statuses } = build();

  await app.start();

  assert.deepStrictEqual(statuses(), ['pass', 'pass', 'pass']);
  assert.equal(app.running, false);
  assert.match(app.summary, /^Everything works/);
  // The signals of the two ends crossed the server, each under its lane.
  assert.deepStrictEqual(
    seen.signals.map(([path, { lane, signal }]) => [path, lane, signal]),
    [['/diagnostic-signal', 'to_callee', 'offer'], ['/diagnostic-signal', 'to_caller', 'answer']],
  );
});

test('the page hears what came back through the test, until the dialog closes', async () => {
  const { app, seen } = build();
  await app.start();

  mock.timers.tick(50);
  assert.equal(app.level, 50);
  const [heard] = app.$refs.monitor.srcObject.getTracks();
  assert.notEqual(heard, seen.microphones[0], 'not straight from the microphone');

  app.stop();
  assert.equal(app.level, null);
  assert.equal(app.$refs.monitor.srcObject, null);
  assert.deepStrictEqual(seen.meshes.map(({ closed }) => closed), [true, true]);
  assert.deepStrictEqual(seen.contexts.map(({ closed }) => closed), [true]);
  assert.equal(seen.microphones[0].stopped, true);
  assert.deepStrictEqual(Array.from(app.steps, ({ status }) => status), ['pending', 'pending', 'pending']);
});

test('how far the network lets the browser see is told apart', async () => {
  for (const [candidates, status, detail] of [
    [['host', 'srflx', 'relay'], 'pass', 'TURN reachable.'],
    [['host', 'srflx'], 'pass', 'STUN reachable (no TURN).'],
    [['host'], 'warn', 'Local network only.'],
    [[], 'fail', 'No candidates gathered.'],
  ]) {
    const { app } = build({ candidates });
    await app.start();
    assert.deepStrictEqual([app.steps[1].status, app.steps[1].detail], [status, detail]);
  }
});

test('calls that work with something amiss are said to need attention', async () => {
  const { app } = build({ candidates: ['host'] });
  await app.start();
  assert.match(app.summary, /some checks need attention/);
});

test('ICE servers the browser refuses are named, and no call is tried', async () => {
  const { app, seen, statuses } = build({ accepts: false });

  await app.start();

  assert.deepStrictEqual(statuses(), ['pass', 'fail', 'pending']);
  assert.equal(app.steps[1].detail, 'ICE servers refused by the browser.');
  assert.match(app.summary, /^Connection problem detected/);
  assert.equal(app.running, false);
  assert.equal(seen.microphones[0].stopped, true);
});

test('a refused microphone does not stop the rest of the test', async () => {
  const { app, statuses } = build({ refused: true });

  await app.start();

  assert.deepStrictEqual(statuses(), ['fail', 'pass', 'pass']);
  assert.match(app.summary, /some checks need attention/);
});

test('a server that sends nothing back is named, and nothing is held', async () => {
  const { app, seen, statuses } = build({ relays: false });

  const testing = app.start();
  await settled();
  mock.timers.tick(25000);
  await testing;

  assert.deepStrictEqual(statuses(), ['pass', 'pass', 'fail']);
  assert.equal(app.steps[2].detail, 'No response from the server relay.');
  assert.match(app.summary, /^Connection problem detected/);
  assert.equal(seen.microphones[0].stopped, true);
  assert.deepStrictEqual(seen.meshes.map(({ closed }) => closed), [true, true]);
});

test('a server that answers over a network that lets nothing through is another failure', async () => {
  const { app } = build({ connects: false });

  const testing = app.start();
  await settled();
  mock.timers.tick(25000);
  await testing;

  assert.match(app.steps[2].detail, /^Server relay OK, but the media connection timed out/);
  assert.equal(app.level, null, 'there is nothing to hear');
});

test('a dialog closed half way reports nothing more', async () => {
  const { app, seen, statuses } = build({ relays: false });

  app.start();
  await settled();
  app.stop();
  mock.timers.tick(25000);
  await settled();

  assert.deepStrictEqual(statuses(), ['pending', 'pending', 'pending']);
  assert.equal(app.summary, '');
  assert.equal(app.running, false);
  assert.equal(seen.microphones[0].stopped, true);
});

test('the signals of an earlier run are not taken for those of this one', async () => {
  const { app, seen } = build({ relays: false });
  app.start();
  await settled();
  const [, late] = seen.signals[0];
  app.stop();
  app.start();
  await settled();

  app.onEcho(late);

  assert.deepStrictEqual(seen.meshes.map(({ received }) => received.length), [0, 0, 0, 0]);
});

test('opening the dialog starts the test', async () => {
  const { app, seen, statuses } = build();
  app.open();
  assert.equal(seen.shown, true);
  await settled();
  assert.deepStrictEqual(statuses(), ['pass', 'pass', 'pass']);
});
