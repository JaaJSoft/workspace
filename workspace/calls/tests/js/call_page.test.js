'use strict';

// The page of a call without its connections (mesh.test.js) nor a browser
// (tests/e2e): who it takes to be there, what it says it sends, and what it
// lets go of on its way out.

const { afterEach, beforeEach, mock, test } = require('node:test');
const assert = require('node:assert');
const { loadScripts } = require('../../../common/tests/js/loader');
const { FakeStream, FakeTrack, settled } = require('./rtc');

const COMMON = 'workspace/common/static/ui/js/';
const LIVE_SINCE = Date.parse('2026-12-26T10:00:00Z');

beforeEach(() => mock.timers.enable({ apis: ['setInterval', 'Date'], now: LIVE_SINCE }));
afterEach(() => mock.timers.reset());

const someone = (uuid, mediaState = {}) => ({
  uuid,
  call: 'call-1',
  user: { id: uuid, username: `user of ${uuid}` },
  media_state: { audio: true, video: false, screen: false, ...mediaState },
});

const answer = (status, body) => ({ ok: status < 400, status, json: async () => body });

// The page of participant p2. `others` are in the call when it comes in,
// `answers` replaces what the server says to a path, and the browser refuses
// every connection unless `connects`.
function build({ others = [], answers = {}, devices = {}, sounds = true, connects = true } = {}) {
  const seen = {
    requests: [], mesh: [], cues: [], alerts: [], captured: [],
    volume: 0,
    closed: false,
    sent: (path) => seen.requests.filter((request) => request.path === path),
  };
  const replies = {
    '/call-1/participants': () => answer(201, { uuid: 'p2' }),
    '/call-1': () => ({ participants: [...others, someone('p2')], live_since: '2026-12-26T10:00:00Z' }),
    '/ice-servers': () => [],
    ...answers,
  };
  const reply = async (path, options = {}) => {
    seen.requests.push({ path, ...options });
    return (replies[path] ?? (() => answer(204)))();
  };
  const capture = (kind) => async () => {
    const stream = new FakeStream([new FakeTrack(kind)]);
    seen.captured.push(stream.getTracks()[0]);
    return stream;
  };
  const camera = devices.camera ?? capture('video');
  const microphone = devices.microphone ?? capture('audio');

  const ctx = loadScripts([
    `${COMMON}uuid.js`,
    `${COMMON}api_errors.js`,
    `${COMMON}latest_only.js`,
    'workspace/calls/ui/static/calls/ui/js/call_page.js',
  ], {
    Date,
    setInterval: (...args) => setInterval(...args),
    clearInterval: (...args) => clearInterval(...args),
    close: () => { seen.closed = true; },
    MediaStream: FakeStream,
    AudioContext: class {
      // A page nobody clicked in may only listen once it has a microphone.
      resume() { seen.listens = seen.captured.length > 0; }
    },
    audioLevelOf: () => () => seen.volume,
    playCallCue: (_context, name) => seen.cues.push(name),
    AppAlert: { error: (message) => seen.alerts.push(message) },
    callsApi: { send: reply, read: reply },
    navigator: {
      mediaDevices: {
        getUserMedia: (wanted) => (wanted.video ? camera() : microphone()),
        getDisplayMedia: devices.screen ?? capture('video'),
      },
    },
    CallMesh: class {
      constructor(options) {
        seen.connection = options;
      }

      connect(uuid, leads) {
        if (!connects) throw new Error('refused');
        seen.mesh.push(['connect', uuid, leads]);
      }

      receive(uuid, signal) { seen.mesh.push(['receive', uuid, signal]); }

      showVideo(track) { seen.mesh.push(['showVideo', track]); }

      disconnect(uuid) { seen.mesh.push(['disconnect', uuid]); }

      close() { seen.mesh.push(['close']); }
    },
  });
  const page = Object.assign(ctx.callPage('call-1', sounds), {
    $nextTick: (run) => run(),
    $refs: { draft: { focus: () => { seen.focused = true; } } },
  });
  return { page, seen };
}

async function enter(options) {
  const { page, seen } = build(options);
  await page.join();
  return { page, seen };
}

const names = (page) => Array.from(page.participants, ({ uuid }) => uuid);

// A camera or a screen its person takes their time to hand over: `open` is
// what the browser is asked, `handOver` is their answer.
function slowCapture() {
  const track = new FakeTrack('video');
  let handOver;
  const handed = new Promise((resolve) => { handOver = () => resolve(new FakeStream([track])); });
  return { track, open: () => handed, handOver };
}

// ── Coming in ────────────────────────────────────────────

test('coming in connects to everyone there, each pair with one end leading', async () => {
  const { page, seen } = await enter({ others: [someone('p1'), someone('p3')] });

  assert.equal(page.stage, 'in');
  assert.equal(page.me, 'p2');
  assert.deepStrictEqual(names(page), ['p1', 'p3', 'p2']);
  assert.deepStrictEqual(seen.mesh, [['connect', 'p1', true], ['connect', 'p3', false]]);
  assert.deepStrictEqual(seen.cues, ['join']);
});

test('what is told while the page comes in waits for it', async () => {
  const { page, seen } = build({ others: [someone('p1')] });

  const joining = page.join();
  const told = [
    // Already in the list the page reads.
    page.onJoined(someone('p1')),
    page.onJoined(someone('p3')),
    page.onSignal({ participant: 'p3', recipient: 'p2', signal: 'offer' }),
    page.onLeft({ uuid: 'p1' }),
  ];
  assert.deepStrictEqual(seen.mesh, []);
  await Promise.all([joining, ...told]);

  assert.deepStrictEqual(seen.mesh, [
    ['connect', 'p1', true], ['connect', 'p3', false], ['receive', 'p3', 'offer'], ['disconnect', 'p1'],
  ]);
  assert.deepStrictEqual(names(page), ['p2', 'p3']);
});

test('without a microphone the page stays out, and nobody is told', async () => {
  const { page, seen } = await enter({
    devices: { microphone: async () => { throw new Error('denied'); } },
  });

  assert.equal(page.stage, 'out');
  assert.equal(page.why, 'Microphone permission is required to join a call.');
  assert.deepStrictEqual(seen.requests, []);
  assert.deepStrictEqual(seen.cues, []);
});

test('a call that lets nobody in says why, and the microphone is let go', async () => {
  const { page, seen } = await enter({
    answers: { '/call-1/participants': () => answer(409, { detail: 'Call is full.' }) },
  });

  assert.equal(page.stage, 'out');
  assert.equal(page.why, 'Call is full.');
  assert.equal(seen.captured[0].stopped, true);
  assert.equal(seen.requests.length, 1);
});

test('a page that cannot read the call it came into, or is not in it, leaves it', async () => {
  // Empty: so long after coming in that the server no longer counts it.
  const empty = { participants: [], live_since: null };
  for (const call of [null, empty]) {
    const { page, seen } = await enter({ answers: { '/call-1': () => call } });

    assert.equal(page.stage, 'out');
    assert.equal(page.why, 'Could not join the call.');
    assert.equal(seen.sent('/participants/p2')[0].method, 'DELETE');
  }
});

test('whatever breaks on the way in, the page says so and holds nothing', async () => {
  const cutShort = { ok: true, status: 201, json: async () => JSON.parse('{"uuid":') };
  for (const broken of [
    { answers: { '/call-1/participants': () => cutShort } },
    { others: [someone('p1')], connects: false },
  ]) {
    const { page, seen } = await enter(broken);
    assert.equal(page.stage, 'out');
    assert.equal(page.why, 'Could not join the call.');
    assert.equal(seen.captured[0].stopped, true);
  }
});

test('coming in again after leaving starts from nothing', async () => {
  const { page, seen } = await enter({ others: [someone('p1')] });
  await page.onSaid({ call: 'call-1', sender: { id: 1 }, text: 'Hello' });
  page.leave();

  await page.join();

  assert.equal(page.stage, 'in');
  assert.equal(page.messages.length, 0);
  assert.deepStrictEqual(names(page), ['p1', 'p2']);
  assert.equal(seen.captured[1].stopped, false);
});

// ── Going out ────────────────────────────────────────────

test('leaving lets go of everything the page held', async () => {
  const { page, seen } = await enter({ others: [someone('p1')] });
  await page.toggleVideo('video');
  seen.requests.length = 0;

  page.leave();
  mock.timers.tick(20000);

  assert.equal(page.stage, 'out');
  assert.equal(page.why, 'You left the call.');
  assert.deepStrictEqual(seen.captured.map(({ stopped }) => stopped), [true, true]);
  assert.deepStrictEqual(seen.mesh.at(-1), ['close']);
  assert.equal(seen.requests.length, 1, 'no heartbeat follows');
  assert.equal(seen.requests[0].path, '/participants/p2');
  assert.equal(seen.requests[0].method, 'DELETE');
  assert.equal(seen.requests[0].keepalive, true);
  assert.equal(seen.cues.at(-1), 'leave');
});

// Leaves with the button of the page. The server takes its time: it answers
// when the test calls `answered`.
async function leaveAndClose() {
  let answerLeaving;
  const { page, seen } = await enter({
    answers: {
      '/participants/p2': () => new Promise((resolve) => {
        answerLeaving = () => resolve(answer(204));
      }),
    },
  });
  const leaving = page.leaveAndClose();
  return { page, seen, answered: () => { answerLeaving(); return leaving; } };
}

test('the tab closes once the server knows its person left', async () => {
  const { page, seen, answered } = await leaveAndClose();
  await settled();
  assert.equal(page.stage, 'out');
  assert.equal(seen.closed, false, 'the request could go with the tab');

  await answered();

  assert.equal(seen.closed, true);
});

test('the tab stays when its person came in again before the answer', async () => {
  const { page, seen, answered } = await leaveAndClose();
  await page.join();

  await answered();

  assert.equal(page.stage, 'in');
  assert.equal(seen.closed, false);
});

test('a page that is out has nothing left to say when it closes', async () => {
  const { page, seen } = await enter();
  page.leave();
  seen.requests.length = 0;

  page.leave();

  assert.deepStrictEqual(seen.requests, []);
  assert.deepStrictEqual(seen.cues, ['join', 'leave']);
});

test('the page says that it is there, and goes once the server forgot it', async () => {
  let status = 204;
  const { page, seen } = await enter({
    answers: { '/participants/p2/heartbeat': () => (status ? answer(status) : null) },
  });

  mock.timers.tick(10000);
  await settled();
  assert.equal(seen.sent('/participants/p2/heartbeat').length, 2);

  // A server that restarts, or a network that is down, is not a refusal.
  for (status of [502, null]) {
    mock.timers.tick(5000);
    await settled();
    assert.equal(page.stage, 'in');
  }

  status = 404;
  mock.timers.tick(5000);
  await settled();
  assert.equal(page.stage, 'out');
  assert.match(page.why, /^You are no longer in the call/);
  assert.equal(seen.sent('/participants/p2').length, 0, 'nothing is left to leave');
});

test('the last beat of a visit does not put the next one out', async () => {
  let participant = 'p2';
  let refuse;
  const { page } = await enter({
    answers: {
      '/call-1/participants': () => answer(201, { uuid: participant }),
      '/participants/p2/heartbeat': () => new Promise((resolve) => {
        refuse = () => resolve(answer(404));
      }),
    },
  });
  mock.timers.tick(5000);
  page.leave();
  participant = 'p4';
  await page.join();

  refuse();
  await settled();

  assert.equal(page.stage, 'in');
  assert.equal(page.me, 'p4');
});

test('another page of the same person takes the place of this one', async () => {
  const { page, seen } = await enter({ others: [someone('p1')] });

  await page.onLeft({ uuid: 'p2' });

  assert.equal(page.stage, 'out');
  assert.match(page.why, /opened on another page/);
  assert.deepStrictEqual(seen.mesh.at(-1), ['close']);
});

// ── The others ───────────────────────────────────────────

test('whoever comes and goes is heard coming and going', async () => {
  const { page, seen } = await enter();

  await page.onJoined(someone('p3'));
  seen.connection.onStream('p3', new FakeStream([new FakeTrack('audio')]));
  assert.deepStrictEqual(names(page), ['p2', 'p3']);

  await page.onLeft({ uuid: 'p3' });
  assert.deepStrictEqual(names(page), ['p2']);
  assert.deepStrictEqual(Object.keys(page.streams), []);
  assert.deepStrictEqual(seen.cues, ['join', 'peerJoin', 'peerLeave']);
});

test('a page whose sounds are off plays none', async () => {
  const { page, seen } = await enter({ sounds: false });

  await page.onJoined(someone('p3'));
  page.toggleMicrophone();
  page.leave();

  assert.deepStrictEqual(seen.cues, []);
});

test('what another call of the same person tells changes nothing here', async () => {
  const { page, seen } = await enter();

  await page.onJoined({ ...someone('p9'), call: 'call-2' });
  await page.onLeft({ uuid: 'p9' });
  await page.onSignal({ participant: 'p9', recipient: 'p8', signal: 'offer' });
  await page.onSaid({ call: 'call-2', sender: { id: 9 }, text: 'Hello' });

  assert.deepStrictEqual(names(page), ['p2']);
  assert.deepStrictEqual(seen.mesh, []);
  assert.equal(page.messages.length, 0);
});

test('what someone sends follows what they say of it', async () => {
  const { page } = await enter({ others: [someone('p1')] });
  assert.equal(page.showsVideo(page.participants[0]), false);

  await page.onUpdated({ uuid: 'p1', media_state: { audio: false, video: true, screen: false } });

  assert.equal(page.showsVideo(page.participants[0]), true);
  assert.equal(page.participants[0].media_state.audio, false);
});

test('whoever is loud enough is speaking, for as long as they are', async () => {
  const { page, seen } = await enter({ others: [someone('p1')] });
  seen.connection.onStream('p1', new FakeStream([new FakeTrack('audio')]));

  seen.volume = 0.2;
  mock.timers.tick(100);
  assert.deepStrictEqual({ ...page.speaking }, { p1: true, p2: true });

  seen.volume = 0.01;
  mock.timers.tick(100);
  assert.deepStrictEqual({ ...page.speaking }, { p1: false, p2: false });
});

test('voices are listened to before anyone clicked in the page', async () => {
  const { seen } = await enter();

  assert.equal(seen.listens, true);
});

test('the call counts its people and its time', async () => {
  const { page } = await enter({ others: [someone('p1')] });
  assert.equal(page.participantCount(), '2 participants');
  assert.equal(page.duration(), '00:00');

  mock.timers.tick(65000);
  assert.equal(page.duration(), '01:05');

  page.now = LIVE_SINCE + 3661000;
  assert.equal(page.duration(), '01:01:01');
});

// ── What this page sends ─────────────────────────────────

test('the microphone is turned off at its source, and the others are told', async () => {
  const { page, seen } = await enter();

  page.toggleMicrophone();

  assert.equal(seen.captured[0].enabled, false);
  const [{ body }] = seen.sent('/participants/p2/heartbeat');
  assert.deepStrictEqual({ ...body.media_state }, { audio: false, video: false, screen: false });

  page.toggleMicrophone();
  assert.equal(seen.captured[0].enabled, true);
  assert.deepStrictEqual(seen.cues, ['join', 'mute', 'unmute']);
});

test('an echo that comes late takes back nothing of what the page sends', async () => {
  const { page } = await enter();
  page.toggleMicrophone();
  page.toggleMicrophone();

  await page.onUpdated({ uuid: 'p2', media_state: { audio: false, video: false, screen: false } });

  assert.equal(page.participants[0].media_state.audio, true);
});

test('a camera is shown until it is turned off', async () => {
  const { page, seen } = await enter();

  await page.toggleVideo('video');
  const camera = seen.captured[1];
  assert.deepStrictEqual({ ...page.media }, { audio: true, video: true, screen: false });
  assert.deepStrictEqual(seen.mesh.at(-1), ['showVideo', camera]);
  assert.equal(page.streams.p2.getTracks()[0], camera);

  await page.toggleVideo('video');
  assert.equal(camera.stopped, true);
  assert.deepStrictEqual(seen.mesh.at(-1), ['showVideo', null]);
  assert.equal(page.media.video, false);
});

test('a screen takes the place of the camera', async () => {
  const { page, seen } = await enter();
  await page.toggleVideo('video');

  await page.toggleVideo('screen');

  const [, camera, screen] = seen.captured;
  assert.equal(camera.stopped, true);
  assert.deepStrictEqual(seen.mesh.at(-1), ['showVideo', screen]);
  assert.deepStrictEqual({ ...page.media }, { audio: true, video: false, screen: true });
});

test('a screen no longer shared from the bar of the browser is hidden', async () => {
  const { page, seen } = await enter();
  await page.toggleVideo('screen');

  seen.captured[1].onended();

  assert.equal(page.media.screen, false);
  assert.deepStrictEqual(seen.mesh.at(-1), ['showVideo', null]);
});

test('a camera handed over once the call was left is let go at once', async () => {
  const camera = slowCapture();
  const { page, seen } = await enter({ devices: { camera: camera.open } });

  const turningOn = page.toggleVideo('video');
  page.leave();
  camera.handOver();
  await turningOn;

  assert.equal(camera.track.stopped, true);
  assert.equal(page.media.video, false);
  assert.deepStrictEqual(seen.mesh.at(-1), ['close']);
});

test('a screen is shared although the camera was turned off while it was chosen', async () => {
  const screen = slowCapture();
  const { page, seen } = await enter({ devices: { screen: screen.open } });
  await page.toggleVideo('video');

  const sharing = page.toggleVideo('screen');
  await page.toggleVideo('video');
  screen.handOver();
  await sharing;

  assert.equal(screen.track.stopped, false);
  assert.deepStrictEqual(seen.mesh.at(-1), ['showVideo', screen.track]);
  assert.deepStrictEqual({ ...page.media }, { audio: true, video: false, screen: true });
});

test('a camera that is refused says so, a list of screens that is closed does not', async () => {
  const refuse = async () => { throw new Error('denied'); };
  const { page, seen } = await enter({ devices: { camera: refuse, screen: refuse } });

  await page.toggleVideo('screen');
  assert.deepStrictEqual(seen.alerts, []);

  await page.toggleVideo('video');
  assert.deepStrictEqual(seen.alerts, ['Camera permission is required to turn on video.']);
  assert.deepStrictEqual({ ...page.media }, { audio: true, video: false, screen: false });
});

test('a signal goes from this participant to the one it is for', async () => {
  const { seen } = await enter();

  seen.connection.send('p1', { candidate: 'here' });

  const [{ body }] = seen.sent('/participants/p2/signal');
  assert.deepStrictEqual({ ...body }, { recipient: 'p1', signal: { candidate: 'here' } });
});

// ── The tiles ────────────────────────────────────────────

test('a stream is set on its element once', async () => {
  const { page } = await enter({ others: [someone('p1')] });
  let set = 0;
  const element = { stream: null, get srcObject() { return this.stream; }, set srcObject(stream) { set += 1; this.stream = stream; } };

  page.play(element, 'p1');
  assert.equal(set, 0, 'nothing comes from them yet');

  page.streams.p1 = new FakeStream();
  page.play(element, 'p1');
  page.play(element, 'p1');
  assert.equal(set, 1);
  assert.equal(element.stream, page.streams.p1);
});

test('whoever shares their screen is shown large, unless told otherwise', async () => {
  const { page } = await enter({ others: [someone('p1'), someone('p3', { screen: true })] });
  assert.equal(page.spotlight(), 'p3');

  page.pin('p3');
  assert.equal(page.spotlight(), null, 'everyone alike');

  page.pin('p1');
  assert.equal(page.spotlight(), 'p1');
});

test('someone shown large who leaves makes room', async () => {
  const { page } = await enter({ others: [someone('p1')] });
  page.pin('p1');

  await page.onLeft({ uuid: 'p1' });

  assert.equal(page.spotlight(), null);
});

test('one\'s own screen is not shown large to oneself', async () => {
  const { page } = await enter({ others: [someone('p1')] });
  await page.toggleVideo('screen');
  assert.equal(page.spotlight(), null);
});

test('one\'s own tile is put aside, and everyone\'s under whoever is shown large', async () => {
  const { page } = await enter({ others: [someone('p1'), someone('p3')] });
  const places = () => Array.from(page.participants, (person) => [person.uuid, page.place(person)]);
  assert.deepStrictEqual(places(), [['p1', 'grid'], ['p3', 'grid'], ['p2', 'corner']]);

  page.pin('p1');
  assert.deepStrictEqual(places(), [['p1', 'large'], ['p3', 'strip'], ['p2', 'strip']]);
});

test('the tiles make a grid as square as it can be, one\'s own left out', async () => {
  const { page } = await enter();
  const grids = [];
  for (const uuid of ['p3', 'p4', 'p5', 'p6', 'p7']) {
    await page.onJoined(someone(uuid));
    grids.push([page.columns()['--wide'], page.columns()['--tall']]);
  }
  assert.deepStrictEqual(grids, [[1, 1], [2, 1], [2, 2], [2, 2], [3, 2]]);

  page.pin('p3');
  assert.deepStrictEqual({ ...page.columns() }, { '--wide': 5, '--tall': 5 }, 'a row under the large one');
});

// ── The chat ─────────────────────────────────────────────

test('messages are counted until the chat is opened', async () => {
  const { page, seen } = await enter();
  const said = { call: 'call-1', sender: { id: 1, username: 'alice' }, text: 'Hello' };

  await page.onSaid(said);
  assert.equal(page.unread, 1);

  page.toggleChat();
  assert.equal(page.unread, 0);
  assert.equal(seen.focused, true);

  await page.onSaid(said);
  assert.equal(page.unread, 0);
  assert.deepStrictEqual(Array.from(page.messages, ({ text }) => text), ['Hello', 'Hello']);
});

test('a message is sent as it was written, less the spaces around it', async () => {
  const { page, seen } = await enter();
  page.draft = '   ';
  await page.say();
  assert.equal(seen.sent('/participants/p2/say').length, 0);

  page.draft = '  Hello  everyone ';
  await page.say();

  assert.equal(seen.sent('/participants/p2/say')[0].body.text, 'Hello  everyone');
  assert.equal(page.draft, '');
});

test('a message that did not go is handed back, unless another was begun', async () => {
  const { page, seen } = await enter({
    answers: { '/participants/p2/say': () => answer(400, { text: ['Too long.'] }) },
  });
  page.draft = 'Hello';
  await page.say();
  assert.equal(page.draft, 'Hello');
  assert.deepStrictEqual(seen.alerts, ['Too long.']);

  const sending = page.say();
  page.draft = 'Something else';
  await sending;
  assert.equal(page.draft, 'Something else');
});
