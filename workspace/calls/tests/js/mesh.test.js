'use strict';

// Two people connect because one of them offers and the other answers, and
// because the one who offers does it again for as long as nothing came of it.

const { afterEach, beforeEach, mock, test } = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');
const { FakeConnection, FakeStream, FakeTrack, settled } = require('./rtc');

const OFFER = { description: { type: 'offer', sdp: 'offer 1' } };
const ANSWER = { description: { type: 'answer', sdp: 'answer' } };

beforeEach(() => {
  FakeConnection.opened.length = 0;
  mock.timers.enable({ apis: ['setTimeout'] });
});
afterEach(() => mock.timers.reset());

function build() {
  const seen = { sent: [], streams: [], connected: [], warnings: [] };
  const ctx = loadScript('workspace/calls/ui/static/calls/ui/js/mesh.js', {
    RTCPeerConnection: FakeConnection,
    MediaStream: FakeStream,
    setTimeout: (...args) => setTimeout(...args),
    clearTimeout: (...args) => clearTimeout(...args),
    console: { warn: (...args) => seen.warnings.push(args) },
  });
  const microphone = new FakeStream([new FakeTrack('audio')]);
  const mesh = new ctx.CallMesh({
    iceServers: [{ urls: 'stun:example.org' }],
    microphone,
    send: (uuid, signal) => seen.sent.push([uuid, signal]),
    onStream: (uuid, stream) => seen.streams.push([uuid, stream.getTracks().length]),
    onConnected: (uuid) => seen.connected.push(uuid),
  });
  const offers = () => seen.sent.filter(([, signal]) => signal.description?.type === 'offer').length;
  return { mesh, microphone, seen, offers };
}

test('the leading end offers, its microphone and a place for a video', async () => {
  const { mesh, microphone, seen } = build();

  mesh.connect('bob', true);
  await settled();

  const [connection] = FakeConnection.opened;
  assert.deepStrictEqual(Array.from(connection.options.iceServers), [{ urls: 'stun:example.org' }]);
  assert.deepStrictEqual(connection.lanes.map(({ sender }) => sender.track), [microphone.getTracks()[0], null]);
  assert.equal(seen.sent.length, 1);
  const [recipient, signal] = seen.sent[0];
  assert.equal(recipient, 'bob');
  assert.equal(signal.description, connection.localDescription);
});

test('the other end says nothing until it is offered', async () => {
  const { mesh, seen } = build();
  mesh.connect('bob', false);
  await settled();
  assert.deepStrictEqual(seen.sent, []);

  await mesh.receive('bob', OFFER);

  assert.deepStrictEqual(seen.sent.map(([to, { description }]) => [to, description.type]), [['bob', 'answer']]);
});

test('a camera goes both ways through the place the offer opened', async () => {
  const { mesh } = build();
  mesh.connect('bob', false);
  await mesh.receive('bob', OFFER);
  const camera = new FakeTrack('video');

  mesh.showVideo(camera);

  const videos = FakeConnection.opened[0].lanes.filter(({ receiver }) => receiver.track.kind === 'video');
  assert.equal(videos.length, 1, 'a place of its own would never reach the other end');
  assert.equal(videos[0].direction, 'sendrecv');
  assert.equal(videos[0].sender.track, camera);
});

test('a video shows to everyone, those who come in later included', async () => {
  const { mesh } = build();
  mesh.connect('early', true);
  const camera = new FakeTrack('video');
  mesh.showVideo(camera);
  mesh.connect('offered', true);
  mesh.connect('answered', false);
  await mesh.receive('answered', OFFER);

  assert.deepStrictEqual(FakeConnection.opened.map((one) => one.shows() === camera), [true, true, true]);

  mesh.showVideo(null);
  assert.deepStrictEqual(FakeConnection.opened.map((one) => one.shows()), [null, null, null]);
});

test('a candidate that overtakes its description waits for it', async () => {
  const { mesh } = build();
  mesh.connect('bob', false);
  const [connection] = FakeConnection.opened;

  await mesh.receive('bob', { candidate: 'first' });
  await mesh.receive('bob', { candidate: 'second' });
  assert.deepStrictEqual(connection.candidates, []);

  await mesh.receive('bob', OFFER);
  await mesh.receive('bob', { candidate: 'third' });

  assert.deepStrictEqual(connection.candidates, ['first', 'second', 'third']);
});

test('the candidates the browser finds go to the other end, not the mark of their end', () => {
  const { mesh, seen } = build();
  mesh.connect('bob', false);

  FakeConnection.opened[0].onicecandidate({ candidate: 'mine' });
  FakeConnection.opened[0].onicecandidate({ candidate: null });

  assert.equal(JSON.stringify(seen.sent), JSON.stringify([['bob', { candidate: 'mine' }]]));
});

test('what comes in is handed over as one stream that grows', () => {
  const { mesh, seen } = build();
  mesh.connect('bob', true);

  FakeConnection.opened[0].ontrack({ track: new FakeTrack('audio') });
  FakeConnection.opened[0].ontrack({ track: new FakeTrack('video') });

  assert.deepStrictEqual(seen.streams, [['bob', 1], ['bob', 2]]);
});

test('an offer nothing came of is made again, five times in a row', async () => {
  const { mesh, offers } = build();
  mesh.connect('bob', true);
  await settled();
  assert.equal(offers(), 1);

  for (let attempt = 0; attempt < 8; attempt += 1) {
    mock.timers.tick(15000);
    await settled();
  }

  assert.equal(offers(), 5);
  assert.equal(FakeConnection.opened[0].restarts, 4);
});

test('a connection that is made stops the offers, and is said', async () => {
  const { mesh, offers, seen } = build();
  mesh.connect('bob', true);
  await settled();
  await mesh.receive('bob', ANSWER);

  FakeConnection.opened[0].reach('connected');
  mock.timers.tick(60000);
  await settled();

  assert.deepStrictEqual(seen.connected, ['bob']);
  assert.equal(offers(), 1);
});

test('a connection that drops for a moment is left alone', async () => {
  const { mesh, offers } = build();
  mesh.connect('bob', true);
  await settled();
  const [connection] = FakeConnection.opened;
  connection.reach('connected');

  connection.reach('disconnected');
  mock.timers.tick(2000);
  connection.reach('connected');
  mock.timers.tick(60000);
  await settled();

  assert.equal(offers(), 1);
});

test('a connection that stays down is offered again by the leading end alone', async () => {
  for (const [leads, expected] of [[true, 2], [false, 0]]) {
    FakeConnection.opened.length = 0;
    const { mesh, offers } = build();
    mesh.connect('bob', leads);
    await settled();
    const [connection] = FakeConnection.opened;
    connection.reach('connected');

    connection.reach('failed');
    mock.timers.tick(3000);
    await settled();

    assert.equal(offers(), expected);
  }
});

test('someone who left is let go of, and no longer heard', async () => {
  const { mesh, offers, seen } = build();
  mesh.connect('bob', true);
  await settled();

  mesh.disconnect('bob');
  await mesh.receive('bob', ANSWER);
  mock.timers.tick(60000);
  await settled();

  const [connection] = FakeConnection.opened;
  assert.equal(connection.closed, true);
  assert.equal(connection.remoteDescription, null);
  assert.equal(offers(), 1);
  assert.deepStrictEqual(seen.warnings, []);
});

test('the end of a call closes every connection', () => {
  const { mesh } = build();
  mesh.connect('bob', true);
  mesh.connect('carol', false);

  mesh.close();

  assert.deepStrictEqual(FakeConnection.opened.map(({ closed }) => closed), [true, true]);
});

test('a description the browser refuses costs that connection alone', async () => {
  const { mesh, seen } = build();
  mesh.connect('bob', true);
  mesh.connect('carol', true);
  FakeConnection.opened[0].setRemoteDescription = async () => { throw new Error('refused'); };

  await mesh.receive('bob', ANSWER);
  await mesh.receive('carol', ANSWER);

  assert.equal(seen.warnings.length, 1);
  assert.equal(FakeConnection.opened[1].remoteDescription, ANSWER.description);
});
