const test = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');

// What base.html loads on every page, ahead of faces.js.
const API_ERRORS = ['workspace/common/static/ui/js/uuid.js', 'workspace/common/static/ui/js/text.js', 'workspace/common/static/ui/js/api_errors.js'];
const FACES_JS = 'workspace/photos/ui/static/photos/ui/js/faces.js';
const API = '/api/v1/photos';
const PEOPLE = '/api/v1/people';
const PAGE = 'limit=1000&offset=0';

function mixin(documentData = {}) {
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: {
      getElementById: (id) => (id in documentData ? { textContent: JSON.stringify(documentData[id]) } : null),
    },
  });
  return ctx.photosFacesMixin();
}

// An answer of the API as the page reads one. A paged list says in a header
// whether more rows follow; no data is a 204.
function reply(data, { status = data === undefined ? 204 : 200, more = false } = {}) {
  return {
    isReply: true,
    ok: status < 400,
    status,
    headers: { get: (name) => (name === 'X-Has-More' ? String(more) : null) },
    json: async () => data,
  };
}

const refusal = (status, data) => reply(data, { status });

// faces.js on a page whose requests are recorded as [method, url, body] and
// answered by `respond`: the data of a 200, a reply(), or nothing for a 204.
function api(respond = () => undefined, globals = {}) {
  const requests = [];
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: { getElementById: () => null },
    getCSRFToken: () => 'token',
    fetch: async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push([options.method, url, body]);
      const answer = respond(url, options.method, body);
      return answer && answer.isReply ? answer : reply(answer);
    },
    ...globals,
  });
  return { ctx, requests };
}

// An element standing for any dialog of the page; it embeds no JSON.
const DIALOGS = { getElementById: () => ({ showModal() {}, close() {} }) };

const ALICE = { uuid: 'a', person: null, photo_count: 7, cover_url: '/a' };
const BOB = { uuid: 'b', person: null, photo_count: 1, cover_url: '/b' };
const CAROL = { uuid: 'c', person: null, photo_count: 3, cover_url: '/c' };

const ANN = { uuid: 'p-ann', name: 'Ann' };
const BEA = { uuid: 'p-bea', name: 'Bea' };

// A face as the API lists one.
const face = (uuid, cluster = null, person = null) => ({
  uuid,
  cluster: cluster ? { uuid: cluster } : null,
  person,
  assignment: 'auto',
});

test('the page state is read from the embedded JSON', () => {
  const faces = mixin({ 'photos-faces-enabled': true, 'photos-cluster-data': { uuid: 'a', hidden: false } });

  assert.equal(faces.facesEnabled(), true);
  assert.equal(faces.currentCluster().uuid, 'a');
});

test('without the embedded JSON, faces are off and no person is on screen', () => {
  const faces = mixin();

  assert.equal(faces.facesEnabled(), false);
  assert.equal(faces.currentCluster(), null);
});

test('taking a face out names the person it leaves, when they have a name', () => {
  const faces = mixin();

  assert.equal(faces.notPersonLabel('Alice'), 'Not Alice');
  assert.equal(faces.notPersonLabel(undefined), 'Not this person');
});

// ── Lists of the API ────────────────────────────────

test('a paged list is read to its end, a thousand rows at a time', async () => {
  const { ctx, requests } = api((url) => (url.endsWith('offset=0')
    ? reply([{ uuid: 'first' }], { more: true })
    : reply([{ uuid: 'second' }])));

  const clusters = await ctx.visibleClusters();

  assert.deepEqual(Array.from(clusters, (c) => c.uuid), ['first', 'second']);
  assert.deepEqual(requests.map(([, url]) => url), [
    `${API}/clusters?hidden=false&limit=1000&offset=0`,
    `${API}/clusters?hidden=false&limit=1000&offset=1000`,
  ]);
});

test('a picker opened empty lists the other contacts too, a typed name searches them', () => {
  const { ctx } = api();

  assert.equal(ctx.personsUrl(''), `${API}/persons?include_contacts=true`);
  assert.equal(ctx.personsUrl('  Léa '), `${API}/persons?q=${encodeURIComponent('Léa')}`);
});

// ── "People in this photo" ──────────────────────────

test('a face is offered every cluster but its own, the one of another face marked taken', () => {
  const faces = mixin();
  faces.facesDialog.clusters = [ALICE, BOB, CAROL];
  faces.facesDialog.faces = [face('f1', 'a'), face('f2', 'b')];
  const [first] = faces.facesDialog.faces;

  const offered = Array.from(faces.pickableClusters(first), (c) => c.uuid);

  assert.deepEqual(offered, ['b', 'c']);
  assert.equal(faces.faceClusterTaken(first, BOB).uuid, 'f2');
  assert.equal(faces.faceClusterTaken(first, CAROL), null);
});

function facesDialogPage(respond) {
  const errors = [];
  const { ctx, requests } = api(respond, { AppAlert: { error: (message) => errors.push(message) } });
  const faces = ctx.photosFacesMixin();
  faces.facesDialog.photo = { uuid: 'photo-1' };
  return { faces, requests, errors };
}

// What the dialog reads again after a correction.
const DIALOG_RELOAD = [
  ['GET', `${API}/faces?media=photo-1&${PAGE}`, null],
  ['GET', `${API}/clusters?hidden=false&${PAGE}`, null],
  ['GET', `${API}/persons?include_contacts=true`, null],
];

test('picking a cluster another face of the photo is in sends the face there as it is', async () => {
  const { faces, requests } = facesDialogPage((url, method) => (method === 'GET' ? [] : face('f1', 'b')));
  faces.facesDialog.clusters = [BOB];
  faces.facesDialog.faces = [face('f1'), face('f2', 'b')];

  await faces.assignFace(faces.facesDialog.faces[0], BOB);

  assert.deepEqual(requests, [['PATCH', `${API}/faces/f1`, { cluster: 'b' }], ...DIALOG_RELOAD]);
});

test('saying a face is a contact names the contact, not a cluster', async () => {
  const { faces, requests } = facesDialogPage((url, method) => (method === 'GET' ? [] : face('f1', 'a', ANN)));

  await faces.assignFaceToPerson(face('f1'), ANN);

  assert.deepEqual(requests[0], ['PATCH', `${API}/faces/f1`, { person: 'p-ann' }]);
});

test('confirming and rejecting a face are actions of their own', async () => {
  const { faces, requests, errors } = facesDialogPage((url, method) => (method === 'GET' ? [] : face('f1', 'a')));

  await faces.confirmFace(face('f1', 'a'));
  await faces.rejectFace(face('f1', 'a'));

  assert.deepEqual(requests.filter(([method]) => method !== 'GET'), [
    ['POST', `${API}/faces/f1/confirm`, null],
    ['POST', `${API}/faces/f1/reject`, null],
  ]);
  assert.deepEqual(errors, []);
});

test('a face named after someone new adds the contact first, then gives them the face', async () => {
  const { faces, requests, errors } = facesDialogPage((url, method, body) => {
    if (method === 'GET') return [];
    if (url === PEOPLE) return { uuid: 'p-lea', display_name: body.display_name };
    if (url === `${API}/faces/f1`) return face('f1', 'c-lea', { uuid: 'p-lea', name: 'Léa' });
    return undefined;
  });
  faces.facesDialog.query = '  Léa ';

  await faces.newPersonForFace(face('f1'));

  assert.deepEqual(requests, [
    ['POST', PEOPLE, { display_name: 'Léa' }],
    ['PATCH', `${API}/faces/f1`, { person: 'p-lea' }],
    ['POST', `${API}/clusters/c-lea/use-cover-as-avatar`, null],
    ...DIALOG_RELOAD,
  ]);
  assert.deepEqual(errors, []);
  assert.equal(faces.facesDialog.changed, true);
});

test('a face says who it is', () => {
  const faces = mixin();
  faces.facesDialog.clusters = [{ ...ALICE, person: ANN }, BOB];

  assert.equal(faces.faceLabel(face('f', 'a')), 'Ann');
  assert.equal(faces.faceLabel(face('f', 'b')), 'Unnamed, 1 photo');
  assert.equal(faces.faceLabel(face('f', 'hidden-one')), 'Hidden person');
  assert.equal(faces.faceLabel({ cluster: null, assignment: 'rejected' }), 'Left out of grouping');
  assert.equal(faces.faceLabel({ cluster: null, assignment: 'duplicate' }), 'Already named in this photo');
  assert.equal(faces.faceLabel({ cluster: null, assignment: 'auto' }), 'Not grouped yet');
  faces.facesDialog.photo = { mediaType: 'video' };
  assert.equal(faces.faceLabel({ cluster: null, assignment: 'duplicate' }), 'Already named in this video');
});

test('the picker offers someone already in the photo, as taken, never the face itself', () => {
  const faces = mixin();
  faces.facesDialog.clusters = [
    { uuid: 'c1', person: ANN },
    { uuid: 'c2', person: BEA },
    { uuid: 'c3', person: null },
  ];
  faces.facesDialog.faces = [face('f1', 'c1', ANN), face('f2', 'c2', BEA)];
  faces.facesDialog.persons = [ANN, BEA, { uuid: 'p-cid', name: 'Cid' }];

  const [first] = faces.facesDialog.faces;
  const offered = Array.from(faces.pickablePersons(first), (p) => p.name);

  // Ann is the face itself; Bea is the other face of the photo, offered to
  // say this face is her instead.
  assert.deepEqual(offered, ['Bea', 'Cid']);
  assert.equal(faces.facePersonTaken(first, BEA).uuid, 'f2');
  assert.equal(faces.facePersonTaken(first, { uuid: 'p-cid' }), null);
  assert.deepEqual(Array.from(faces.pickableClusters(first), (c) => c.uuid), ['c3']);
});

test('a face starting a new person is sent, then the dialog reloads', async () => {
  const { faces, requests } = facesDialogPage((url) => (url.startsWith(`${API}/faces?`) ? [face('f1', 'new')] : []));
  faces.facesDialog.faces = [face('f1', 'a')];

  await faces.startCluster(faces.facesDialog.faces[0]);

  assert.deepEqual(requests, [['POST', `${API}/clusters`, { face: 'f1' }], ...DIALOG_RELOAD]);
  assert.equal(faces.facesDialog.faces[0].cluster.uuid, 'new');
  assert.equal(faces.facesDialog.changed, true);
});

// ── Naming dialog ───────────────────────────────────

test('a name is offered for creation unless a contact already has it', () => {
  const faces = mixin();
  faces.nameDialog.results = [{ uuid: 'p', name: 'Alice' }];

  faces.nameDialog.query = 'alice';
  assert.equal(faces.canCreateName(), false);
  faces.nameDialog.query = 'Alicia';
  assert.equal(faces.canCreateName(), true);
  faces.nameDialog.query = '  ';
  assert.equal(faces.canCreateName(), false);
});

// The naming dialog open on a card of `clusters`; the People API adds Léa.
function namingPage(clusters, respond = () => undefined, pageData = {}) {
  const errors = [];
  const { ctx, requests } = api((url, method, body) => {
    const answer = respond(url, method, body);
    if (answer !== undefined) return answer;
    if (url === PEOPLE) return { uuid: 'p-lea', display_name: body.display_name };
    if (method === 'PATCH') return { uuid: url.split('/').pop(), person: { uuid: body.person } };
    return undefined;
  }, {
    document: {
      getElementById: (id) => (id in pageData
        ? { textContent: JSON.stringify(pageData[id]) }
        : { showModal() {}, close() {} }),
    },
    location: { href: '/photos/people' },
    AppAlert: { error: (message) => errors.push(message) },
  });
  const faces = ctx.photosFacesMixin();
  faces.reloads = [];
  faces._reloadView = async (url) => { faces.reloads.push(url); };
  faces.nameDialog.target = { uuid: null, clusters, person: null };
  return { ctx, faces, requests, errors };
}

test('naming a cluster is one request, whoever its photos already show', async () => {
  const { ctx, requests } = namingPage([]);

  const named = await ctx.nameCluster('c1', 'p-ann');

  assert.deepEqual(requests, [['PATCH', `${API}/clusters/c1`, { person: 'p-ann' }]]);
  assert.equal(named.uuid, 'c1');
});

test('picking a contact names every cluster of the card, one after the other', async () => {
  const { faces, requests, errors } = namingPage(['c1', 'c2']);

  await faces.chooseName(ANN);

  assert.deepEqual(requests, [
    ['PATCH', `${API}/clusters/c1`, { person: 'p-ann' }],
    ['PATCH', `${API}/clusters/c2`, { person: 'p-ann' }],
  ]);
  assert.deepEqual(errors, []);
  assert.deepEqual(faces.reloads, ['/photos/people']);
});

test('a cluster folded into the person\'s own still leads to their page', async () => {
  // Named from its own page, c1 is gone: the answer is the cluster Ann had.
  const { faces, errors } = namingPage(
    ['c1'],
    (url, method) => (method === 'PATCH' ? { uuid: 'c-ann', person: ANN } : undefined),
    { 'photos-cluster-data': { clusters: ['c1'] } },
  );

  await faces.chooseName(ANN);

  assert.deepEqual(errors, []);
  assert.deepEqual(faces.reloads, ['/photos?person=p-ann']);
});

test('a typed name adds the contact to People, names the clusters, then gives the cover', async () => {
  const { faces, requests, errors } = namingPage(['c1', 'c2']);
  faces.nameDialog.query = ' Léa ';

  await faces.createName();

  assert.deepEqual(requests, [
    ['POST', PEOPLE, { display_name: 'Léa' }],
    ['PATCH', `${API}/clusters/c1`, { person: 'p-lea' }],
    ['PATCH', `${API}/clusters/c2`, { person: 'p-lea' }],
    ['POST', `${API}/clusters/c1/use-cover-as-avatar`, null],
  ]);
  assert.deepEqual(errors, []);
  assert.equal(faces.nameDialog.saving, false);
});

test('a cover that cannot be given leaves the name in place', async () => {
  const { faces, errors } = namingPage(['c1'], (url) => (url.endsWith('/use-cover-as-avatar')
    ? refusal(409, { detail: 'This person has no face picture to use yet.' })
    : undefined));
  faces.nameDialog.query = 'Léa';

  await faces.createName();

  assert.deepEqual(errors, []);
  assert.deepEqual(faces.reloads, ['/photos/people']);
});

test('a contact People refuses names nothing', async () => {
  const { faces, requests, errors } = namingPage(['c1'], (url) => (url === PEOPLE
    ? refusal(400, { display_name: ['Ensure this field has no more than 255 characters.'] })
    : undefined));
  faces.nameDialog.query = 'Léa';

  await faces.createName();

  assert.deepEqual(requests, [['POST', PEOPLE, { display_name: 'Léa' }]]);
  assert.deepEqual(errors, ['Ensure this field has no more than 255 characters.']);
  assert.deepEqual(faces.reloads, []);
});

test('a refusal of several values reads as one sentence, the one about them all first', async () => {
  const { faces, errors } = namingPage(['c1'], (url) => (url === PEOPLE
    ? refusal(400, {
      display_name: ['Ensure this field has no more than 255 characters.'],
      non_field_errors: ['A contact needs a name or an email address.'],
    })
    : undefined));
  faces.nameDialog.query = 'Léa';

  await faces.createName();

  assert.deepEqual(errors, ['A contact needs a name or an email address.']);
});

test('a refusal that says nothing names its status', async () => {
  const { faces, errors } = namingPage(['c1'], (url) => (url === PEOPLE ? refusal(502, {}) : undefined));
  faces.nameDialog.query = 'Léa';

  await faces.createName();

  assert.deepEqual(errors, ['Request failed (502)']);
});

test('a naming that fails takes the new contact back out of People', async () => {
  // c2 refuses: Léa would stay in People named after one cluster of two, and
  // a second try would add a namesake.
  const { faces, requests, errors } = namingPage(['c1', 'c2'], (url, method) => (
    method === 'PATCH' && url.endsWith('/clusters/c2')
      ? refusal(409, { detail: 'Another face of this photo is already in that group.' })
      : undefined));
  faces.nameDialog.query = 'Léa';

  await faces.createName();

  assert.deepEqual(requests.at(-1), ['DELETE', `${PEOPLE}/p-lea`, null]);
  assert.deepEqual(errors, ['Another face of this photo is already in that group.']);
  assert.deepEqual(faces.reloads, []);
});

test('a name no face took takes the new contact back out of People', async () => {
  const { ctx, requests } = namingPage([]);

  const person = await ctx.nameAfterNewContact('Léa', async () => null);

  assert.equal(person, null);
  assert.deepEqual(requests, [
    ['POST', PEOPLE, { display_name: 'Léa' }],
    ['DELETE', `${PEOPLE}/p-lea`, null],
  ]);
});

// ── Card menu ───────────────────────────────────────

function cardMenuPage(respond) {
  const alerts = [];
  const { ctx, requests } = api(respond, {
    AppAlert: { success: (message) => alerts.push(message), error: (message) => alerts.push(message) },
    location: { href: '/photos/people' },
  });
  const faces = ctx.photosFacesMixin();
  faces._reloadView = async () => {};
  return { faces, requests, alerts };
}

test('hiding a person hides every cluster of theirs, showing them brings each back', async () => {
  const { faces, requests } = cardMenuPage((url) => ({ uuid: url.split('/').pop() }));
  const card = { uuid: null, clusters: ['c1', 'c2'], person: ANN, hidden: false };

  await faces.runClusterAction('hide', card);
  await faces.runClusterAction('show', card);

  assert.deepEqual(requests, [
    ['PATCH', `${API}/clusters/c1`, { is_hidden: true }],
    ['PATCH', `${API}/clusters/c2`, { is_hidden: true }],
    ['PATCH', `${API}/clusters/c1`, { is_hidden: false }],
    ['PATCH', `${API}/clusters/c2`, { is_hidden: false }],
  ]);
});

test('use as contact photo gives the contact the cover of their first cluster', async () => {
  const { faces, requests, alerts } = cardMenuPage();

  await faces.runClusterAction('avatar', { uuid: null, clusters: ['c1', 'c2'], person: ANN });

  assert.deepEqual(requests, [['POST', `${API}/clusters/c1/use-cover-as-avatar`, null]]);
  assert.deepEqual(alerts, ['Contact photo of Ann updated']);
});

// ── Merge dialog ────────────────────────────────────

test('merge selection toggles', () => {
  const faces = mixin();

  faces.toggleMergeSelection(BOB);
  faces.toggleMergeSelection(CAROL);
  faces.toggleMergeSelection(BOB);

  assert.deepEqual(Array.from(faces.mergeDialog.selected), ['c']);
  assert.equal(faces.isMergeSelected(CAROL), true);
  assert.equal(faces.isMergeSelected(BOB), false);
});

test('a merge refused for two names asks which one to keep, then sends it', async () => {
  const errors = [];
  const { ctx, requests } = api((url, method, body) => (body.person
    ? { uuid: 't', person: BEA }
    : refusal(409, { detail: 'pick', persons: [ANN, BEA] })), {
    document: DIALOGS,
    AppAlert: { error: (message) => errors.push(message) },
  });
  const faces = ctx.photosFacesMixin();
  faces.$ajax = async () => {};
  faces.mergeDialog.target = { uuid: 't', person: BEA };
  faces.mergeDialog.clusters = [{ uuid: 's', members: ['s', 's2'] }];
  faces.mergeDialog.selected = ['s'];

  await faces.submitMerge();
  assert.deepEqual(Array.from(faces.mergeDialog.choices, (c) => c.name), ['Ann', 'Bea']);
  // The name of the person merged into is the one offered first.
  assert.equal(faces.mergeDialog.person, 'p-bea');
  // A named person is merged with every cluster of theirs.
  assert.deepEqual(requests[0], ['POST', `${API}/clusters/t/merge`, { clusters: ['s', 's2'] }]);
  // The refusal is a question, not an error.
  assert.deepEqual(errors, []);

  faces.mergeDialog.person = 'p-ann';
  await faces.submitMerge();
  assert.deepEqual(requests[1][2], { clusters: ['s', 's2'], person: 'p-ann' });
});

test('a merge offers each named person once, never the target itself', () => {
  const { ctx } = api();
  const nina = { uuid: 'p-nina', name: 'Nina' };
  const lea = { uuid: 'p-lea', name: 'Léa' };
  const clusters = [
    { uuid: 't', person: null },
    { uuid: 'nina-big', person: nina },
    { uuid: 'u1', person: null },
    { uuid: 'nina-small', person: nina },
    { uuid: 'lea', person: lea },
  ];

  const offered = Array.from(ctx.mergeCandidates(clusters, { uuid: 't', person: null }), (c) => c.uuid);
  assert.deepEqual(offered, ['nina-big', 'u1', 'lea']);

  const fromLea = Array.from(ctx.mergeCandidates(clusters, { uuid: 'lea', person: lea }), (c) => c.uuid);
  assert.deepEqual(fromLea, ['t', 'nina-big', 'u1']);
});

test('a typed name narrows the merge candidates, accents and case aside', () => {
  const faces = mixin();
  faces.mergeDialog.clusters = [
    { uuid: 'lea', person: { uuid: 'p-lea', name: 'Léa Martin' } },
    { uuid: 'u1', person: null },
    { uuid: 'nina', person: { uuid: 'p-nina', name: 'Nina' } },
  ];
  const visible = () => Array.from(faces.visibleMergeClusters(), (c) => c.uuid);

  assert.deepEqual(visible(), ['lea', 'u1', 'nina']);
  faces.mergeDialog.query = '  LEA ';
  assert.deepEqual(visible(), ['lea']);
  faces.mergeDialog.query = 'zoe';
  assert.deepEqual(visible(), []);
});

test('a picked candidate stays in sight whatever is typed', () => {
  const faces = mixin();
  faces.mergeDialog.clusters = [
    { uuid: 'u1', person: null },
    { uuid: 'nina', person: { uuid: 'p-nina', name: 'Nina' } },
  ];
  faces.toggleMergeSelection({ uuid: 'u1' });
  faces.mergeDialog.query = 'nina';

  assert.deepEqual(Array.from(faces.visibleMergeClusters(), (c) => c.uuid), ['u1', 'nina']);
});

test('the merge dialog opens on the visible clusters, its search cleared', async () => {
  const lea = { uuid: 'p-lea', name: 'Léa' };
  const { ctx, requests } = api(() => [{ uuid: 't', person: lea, photo_count: 4 }, { uuid: 'u1', person: null, photo_count: 2 }], {
    document: DIALOGS,
  });
  const faces = ctx.photosFacesMixin();
  faces.mergeDialog.query = 'nina';

  await faces.openMergeDialog({ uuid: null, clusters: ['t'], person: lea });

  assert.deepEqual(requests, [['GET', `${API}/clusters?hidden=false&${PAGE}`, null]]);
  assert.equal(faces.mergeDialog.query, '');
  // What the dialog shows of the person merged into is the API's cluster.
  assert.equal(faces.mergeDialog.target.uuid, 't');
  assert.equal(faces.mergeDialog.target.person.name, 'Léa');
  assert.deepEqual(Array.from(faces.mergeDialog.clusters, (c) => c.uuid), ['u1']);
});

test('the progress badge follows the total, which moves while the page is open', async () => {
  const { ctx, requests } = api(() => ({ is_enabled: true, analyzed: 12, total: 15 }));
  const progress = ctx.facesProgress(10, 10);
  progress.$ajax = () => {};

  await progress.poll();

  assert.deepEqual(requests, [['GET', `${API}/faces/status`, null]]);
  assert.equal(progress.analyzed, 12);
  assert.equal(progress.total, 15);
});

// ── A person's page ─────────────────────────────────

function coverMixin(confirmAnswer) {
  const asked = [];
  const { ctx, requests } = api(() => undefined, {
    AppDialog: { confirm: async (opts) => { asked.push(opts.title); return confirmAnswer; } },
    AppAlert: { success() {}, error() {} },
  });
  return { faces: ctx.photosFacesMixin(), requests, asked };
}

test('a new cover becomes the contact photo at once when the contact has none', async () => {
  const { faces, requests, asked } = coverMixin(false);

  await faces._offerCoverToContact({ name: 'Ann', has_avatar: false }, 'c1');

  assert.deepEqual(asked, []);
  assert.deepEqual(requests, [['POST', `${API}/clusters/c1/use-cover-as-avatar`, null]]);
});

test('a contact who has a photo keeps it unless the user says to replace it', async () => {
  const declined = coverMixin(false);
  await declined.faces._offerCoverToContact({ name: 'Ann', has_avatar: true }, 'c1');
  assert.equal(declined.asked.length, 1);
  assert.deepEqual(declined.requests, []);

  const accepted = coverMixin(true);
  await accepted.faces._offerCoverToContact({ name: 'Ann', has_avatar: true }, 'c1');
  assert.deepEqual(accepted.requests, [['POST', `${API}/clusters/c1/use-cover-as-avatar`, null]]);
});

test('an unnamed cluster has no contact to offer its cover to', async () => {
  const { faces, requests, asked } = coverMixin(true);

  await faces._offerCoverToContact(null, 'c1');

  assert.deepEqual(asked, []);
  assert.deepEqual(requests, []);
});

// A person's page, the person being clusters c1 and c2; every photo shows
// one face of theirs, in c2, next to a stranger's.
function personPage(respond = () => undefined) {
  const errors = [];
  const person = { uuid: 'p-ann', name: 'Ann', has_avatar: false };
  const { ctx, requests } = api((url, method, body) => {
    const photo = /\/faces\?media=([^&]+)/.exec(url);
    if (photo) return [face('stranger', 'other'), face(`face-${photo[1]}`, 'c2', ANN)];
    return respond(url, method, body);
  }, {
    document: {
      getElementById: (id) => (id === 'photos-cluster-data'
        ? { textContent: JSON.stringify({ uuid: null, clusters: ['c1', 'c2'], person }) }
        : null),
    },
    AppAlert: { success() {}, error: (message) => errors.push(message) },
  });
  const faces = ctx.photosFacesMixin();
  faces.reloads = 0;
  faces._reloadView = async () => { faces.reloads += 1; };
  faces.closeCtxMenu = () => {};
  faces.closeSelectionMenu = () => {};
  faces.selectionBusy = false;
  return { faces, requests, errors };
}

test('use as cover picks the face of the person in that photo, in the cluster it is in', async () => {
  const { faces, requests, errors } = personPage((url) => (url.endsWith('/c2') ? { uuid: 'c2' } : undefined));

  await faces.useAsCover({ uuid: 'p1' });

  assert.deepEqual(requests, [
    ['GET', `${API}/faces?media=p1&${PAGE}`, null],
    ['PATCH', `${API}/clusters/c2`, { cover: 'face-p1' }],
    ['POST', `${API}/clusters/c2/use-cover-as-avatar`, null],
  ]);
  assert.deepEqual(errors, []);
  assert.equal(faces.reloads, 1);
});

test('a face tile of the person becomes their cover, offered to their contact', async () => {
  const { faces, requests, errors } = personPage();
  const tile = { uuid: 'f9', cluster: 'c1', crop_url: '/api/v1/photos/faces/f9/crop' };

  await faces.useFaceAsCover(tile);

  assert.deepEqual(requests, [
    ['PATCH', `${API}/clusters/c1`, { cover: 'f9' }],
    ['POST', `${API}/clusters/c1/use-cover-as-avatar`, null],
  ]);
  assert.deepEqual(errors, []);
  assert.equal(faces.reloads, 1);
});

test('only a face of the person on screen, not their cover yet, is offered as the cover', () => {
  const current = { clusters: ['c1', 'c2'], cover_url: '/crop/cover', person: null };
  const faces = mixin({ 'photos-cluster-data': current });

  assert.equal(faces.faceCoverable({ uuid: 'f', cluster: 'c2', crop_url: '/crop/f' }), true);
  assert.equal(faces.faceCoverable({ uuid: 'f', cluster: 'elsewhere', crop_url: '/crop/f' }), false);
  assert.equal(faces.faceCoverable({ uuid: 'f', cluster: null, crop_url: '/crop/f' }), false);
  assert.equal(faces.faceCoverable({ uuid: 'cover', cluster: 'c1', crop_url: '/crop/cover' }), false);
  assert.equal(faces.faceCoverable(null), false);
  assert.equal(mixin().faceCoverable({ uuid: 'f', cluster: 'c1', crop_url: '/crop/f' }), false);
});

test('not this person detaches the face of every selected photo, past a failure', async () => {
  const { faces, requests, errors } = personPage((url) => (url.includes('face-p2')
    ? refusal(500, {})
    : face('f', null)));
  faces.selection = ['p1', 'p2', 'p3'];

  await faces.rejectSelectionFromCluster();

  assert.deepEqual(requests.filter(([method]) => method === 'POST'), [
    ['POST', `${API}/faces/face-p1/reject`, null],
    ['POST', `${API}/faces/face-p2/reject`, null],
    ['POST', `${API}/faces/face-p3/reject`, null],
  ]);
  assert.deepEqual(errors, ['Could not remove 1 photo']);
  assert.equal(faces.selectionBusy, false);
  assert.equal(faces.reloads, 1);
});

test('a failed reload after not this person is reported, not swallowed', async () => {
  const { faces, errors } = personPage(() => face('f', null));
  faces.selection = ['p1'];
  faces._reloadView = () => Promise.reject(new Error('offline'));

  await faces.rejectSelectionFromCluster();

  assert.deepEqual(errors, ['offline']);
});

// ── Review page ─────────────────────────────────────

function review(documentData = {}) {
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: {
      getElementById: (id) => (id in documentData ? { textContent: JSON.stringify(documentData[id]) } : null),
    },
  });
  return { ctx, component: ctx.facesReview() };
}

const NINA = { uuid: 'n', name: 'Nina Petit', photo_count: 4 };
const NOAH = { uuid: 'o', name: 'Noah', photo_count: 0 };

test('with nothing typed, the suggested person comes first and only once', () => {
  const { ctx } = review();

  const options = Array.from(ctx.reviewOptions('', [NOAH, NINA], NINA));

  assert.deepEqual(options.map((o) => [o.person.uuid, o.suggested]), [['n', true], ['o', false]]);
});

test('a typed name hides the suggestion and offers to add the name', () => {
  const { ctx } = review();

  const options = Array.from(ctx.reviewOptions('Léa', [NINA], NINA));

  assert.deepEqual(options.map((o) => o.kind), ['person', 'create']);
  assert.equal(options[1].name, 'Léa');
});

test('adding a name is not offered when a contact has exactly that name', () => {
  const { ctx } = review();

  const options = Array.from(ctx.reviewOptions(' nina petit ', [NINA], null));

  assert.deepEqual(options.map((o) => o.kind), ['person']);
});

// The review page. A URL of `responses` answers its data (or what its
// function makes of the body), an Error a refusal; without one, the People
// API adds the contact, a cluster answers itself and the rest answers nothing.
function reviewPage({
  cards = [],
  toName = cards.filter((card) => card.kind === 'cluster').length,
  toCheck = cards.length - toName,
  responses = {},
  alerts = [],
} = {}) {
  const requests = [];
  const events = [];
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: {
      getElementById: (id) => (id === 'photos-review-data' ? { textContent: JSON.stringify({ cards, to_name: toName, to_check: toCheck }) } : null),
    },
    getCSRFToken: () => 'token',
    location: { pathname: '/photos/people/review', search: '' },
    setTimeout,
    clearTimeout,
    CustomEvent: class { constructor(type) { this.type = type; } },
    dispatchEvent: (event) => { events.push(event.type); },
    fetch: async (url, options) => {
      // The contact search is not what these tests look at.
      if (url.includes('/persons')) return reply([]);
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({ url, method: options.method, body });
      if (url in responses) {
        const answer = responses[url];
        const data = typeof answer === 'function' ? answer(body) : answer;
        if (data instanceof Error) return refusal(400, { detail: data.message });
        return data && data.isReply ? data : reply(data);
      }
      if (url === PEOPLE) return reply({ uuid: 'p-new', display_name: body.display_name });
      if (options.method === 'PATCH') return reply({ uuid: url.split('/').pop() });
      return reply(undefined);
    },
    AppAlert: {
      success: (message, options) => alerts.push({ type: 'success', message, options }),
      warning: (message) => alerts.push({ type: 'warning', message }),
      error: (message) => alerts.push({ type: 'error', message }),
    },
  });
  const component = ctx.facesReview();
  component.reloads = 0;
  component.$ajax = () => { component.reloads += 1; };
  component.$nextTick = () => {};
  component.$refs = {};
  component.init();
  return { ctx, component, requests, alerts, events };
}

const faces = (...uuids) => uuids.map((uuid) => ({ uuid }));
const BATCH = `${API}/faces/batch`;
// Every face asked changed; the ones an assign moved went to cluster c-moved.
const batchDone = (body) => ({
  changed: body.uuids.map((uuid) => ({ uuid, cluster: { uuid: 'c-moved' } })),
  skipped: [],
  undo_token: `t-${body.action}`,
  cluster: null,
});

const clusterCard = (key, ...uuids) => ({ key, kind: 'cluster', cluster: key, guess: null, faces: faces(...uuids) });

test('naming an unnamed cluster takes the faces left out of it first', async () => {
  const { component, requests } = reviewPage({
    cards: [clusterCard('c1', 'f1', 'f2', 'f3'), clusterCard('c2', 'f4')],
    responses: { [BATCH]: batchDone },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'f2');

  await component.pick(card, { kind: 'person', person: NOAH });

  assert.deepEqual(requests.map((r) => [r.url, r.method, r.body]), [
    [BATCH, 'POST', { action: 'reject', uuids: ['f2'] }],
    [`${API}/clusters/c1`, 'PATCH', { person: 'o' }],
  ]);
  assert.deepEqual(Array.from(component.cards, (c) => c.key), ['c2']);
});

test('a cluster named after someone new adds the contact first, and gives them its cover last', async () => {
  const { component, requests, alerts } = reviewPage({
    cards: [clusterCard('c1', 'f1', 'f2'), clusterCard('c2', 'f3')],
    responses: { [BATCH]: batchDone },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'f2');

  const settled = await component.pick(card, { kind: 'create', name: 'Léa' });

  assert.equal(settled, true);
  assert.deepEqual(requests.map((r) => [r.url, r.method, r.body]), [
    [PEOPLE, 'POST', { display_name: 'Léa' }],
    [BATCH, 'POST', { action: 'reject', uuids: ['f2'] }],
    [`${API}/clusters/c1`, 'PATCH', { person: 'p-new' }],
    [`${API}/clusters/c1/use-cover-as-avatar`, 'POST', null],
  ]);
  assert.equal(alerts[0].message, 'Named Léa');
});

test('a card whose new contact gets no photo is settled all the same', async () => {
  const { component, alerts } = reviewPage({
    cards: [clusterCard('c1', 'f1'), clusterCard('c2', 'f2')],
    responses: { [`${API}/clusters/c1/use-cover-as-avatar`]: new Error('No face picture') },
  });

  const settled = await component.pick(component.cards[0], { kind: 'create', name: 'Léa' });

  assert.equal(settled, true);
  assert.deepEqual(alerts.map((a) => [a.type, a.message]), [['success', 'Named Léa']]);
  assert.equal(component.reloads, 0);
});

test('each card keeps its own faces left out', () => {
  const { component } = reviewPage({ cards: [clusterCard('c1', 'f1', 'f2'), clusterCard('c2', 'f3')] });
  const [first, second] = component.cards;

  component.toggleExcluded(first, 'f1');

  assert.equal(component.keptCount(first), 1);
  assert.equal(component.keptCount(second), 1);
  assert.equal(component.isExcluded(second, 'f1'), false);
});

test('the undo of a named cluster clears the name, then puts back the faces left out', async () => {
  const { component, requests, alerts, events } = reviewPage({
    cards: [clusterCard('c1', 'f1', 'f2'), clusterCard('c2', 'f3')],
    responses: { [BATCH]: batchDone, [`${API}/faces/undo`]: [{ uuid: 'f2' }] },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'f2');
  await component.pick(card, { kind: 'person', person: NOAH });
  requests.length = 0;

  assert.equal(alerts[0].message, 'Named Noah');
  await alerts[0].options.actions[0].onClick();

  assert.deepEqual(requests.map((r) => [r.url, r.method, r.body]), [
    [`${API}/clusters/c1`, 'PATCH', { person: null }],
    [`${API}/faces/undo`, 'POST', { token: 't-reject' }],
  ]);
  assert.equal(alerts.at(-1).message, '1 face put back');
  assert.deepEqual(events, ['photos-faces-changed']);
});

test('a cluster folded into the cluster its person already had offers no undo', async () => {
  const { component, alerts } = reviewPage({
    cards: [clusterCard('c1', 'f1'), clusterCard('c2', 'f2')],
    // Every face of c1 was in a photo Noah is already in: c1 is gone.
    responses: { [`${API}/clusters/c1`]: { uuid: 'c-noah' } },
  });

  await component.pick(component.cards[0], { kind: 'person', person: NOAH });

  assert.equal(alerts[0].message, 'Named Noah');
  assert.deepEqual(Array.from(alerts[0].options.actions), []);
  assert.deepEqual(Array.from(component.cards, (c) => c.key), ['c2']);
});

test('the undo of a hidden cluster shows it again', async () => {
  const { component, requests, alerts } = reviewPage({ cards: [clusterCard('c1', 'f1'), clusterCard('c2', 'f2')] });
  await component.hideCard(component.cards[0]);
  requests.length = 0;

  await alerts[0].options.actions[0].onClick();

  assert.deepEqual(requests.map((r) => r.body), [{ is_hidden: false }]);
  assert.equal(alerts.at(-1).message, 'Put back');
});

test('saying yes to a person confirms the faces kept and takes the others out', async () => {
  const { component, requests, alerts } = reviewPage({
    cards: [{ key: 'k', kind: 'check', guess: NINA, faces: faces('f1', 'f2') }],
    responses: { [BATCH]: batchDone },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'f2');

  await component.pickGuess(card);

  assert.deepEqual(requests.map((r) => r.body), [
    { action: 'confirm', uuids: ['f1'] },
    { action: 'reject', uuids: ['f2'] },
  ]);
  assert.equal(alerts[0].message, '1 face confirmed');
  // One undo puts both batches back.
  assert.equal(alerts[0].options.actions.length, 1);
});

test('leaving every face out makes the guess a no', async () => {
  const { component, requests } = reviewPage({
    cards: [{ key: 'k', kind: 'check', guess: NINA, faces: faces('f1', 'f2') }],
    responses: { [BATCH]: batchDone },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'f1');
  component.toggleExcluded(card, 'f2');

  assert.equal(component.guessLabel(card), 'None of them is Nina Petit');
  assert.equal(component.canPick(card, { kind: 'create', name: 'Léa' }), false);
  await component.pickGuess(card);

  assert.deepEqual(requests.map((r) => r.body), [{ action: 'reject', uuids: ['f1', 'f2'] }]);
});

test('naming someone else moves the kept faces and leaves the others be', async () => {
  const { component, requests, alerts } = reviewPage({
    cards: [{ key: 'k', kind: 'check', guess: NINA, faces: faces('f1', 'f2') }],
    responses: { [BATCH]: batchDone },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'f2');

  await component.pick(card, { kind: 'person', person: NOAH });

  assert.deepEqual(requests.map((r) => r.body), [{ action: 'assign', uuids: ['f1'], data: { person: 'o' } }]);
  assert.equal(alerts[0].message, '1 face moved to Noah');
});

test('faces in no group are named or hidden, the ones left out stay', async () => {
  const loose = (key) => ({ key, kind: 'loose', guess: null, faces: faces('f1', 'f2', 'f3') });
  const { component, requests, alerts } = reviewPage({ cards: [loose('a'), loose('b')], responses: { [BATCH]: batchDone } });
  const [first, second] = component.cards;
  component.toggleExcluded(first, 'f3');
  component.toggleExcluded(second, 'f1');

  await component.pick(first, { kind: 'create', name: 'Léa' });
  await component.hideCard(second);

  // Someone new: the contact, their faces, then the cover of the cluster
  // those faces went to as their photo.
  assert.deepEqual(requests.map((r) => [r.url, r.body]), [
    [PEOPLE, { display_name: 'Léa' }],
    [BATCH, { action: 'assign', uuids: ['f1', 'f2'], data: { person: 'p-new' } }],
    [`${API}/clusters/c-moved/use-cover-as-avatar`, null],
    [BATCH, { action: 'hide', uuids: ['f2', 'f3'] }],
  ]);
  assert.equal(alerts[0].message, '2 faces moved to Léa');
});

test('hiding an unnamed cluster hides the whole group', async () => {
  const { component, requests } = reviewPage({ cards: [clusterCard('c1', 'f1')] });

  await component.hideCard(component.cards[0]);

  assert.deepEqual(requests.map((r) => [r.url, r.body]), [[`${API}/clusters/c1`, { is_hidden: true }]]);
});

test('the last card settled brings the next ones from the server', async () => {
  const { component } = reviewPage({
    cards: [{ key: 'k', kind: 'loose', guess: null, faces: faces('f1') }],
    toCheck: 40,
    responses: { [BATCH]: batchDone },
  });

  await component.hideCard(component.cards[0]);

  assert.equal(component.cards.length, 0);
  assert.equal(component.toCheck, 39);
  assert.equal(component.reloads, 1);
});

test('the header counts people to name apart from faces to check', async () => {
  const { component } = reviewPage({
    cards: [clusterCard('c1', 'f1'), { key: 'k', kind: 'loose', guess: null, faces: faces('f2') }],
    toName: 3,
    toCheck: 5,
    responses: { [BATCH]: batchDone },
  });
  assert.equal(component.leftLabel(), '3 people to name · 5 to check');

  await component.hideCard(component.cards[0]);
  assert.equal(component.leftLabel(), '2 people to name · 5 to check');

  await component.hideCard(component.cards[0]);
  assert.equal(component.leftLabel(), '2 people to name · 4 to check');
});

test('a count that reached zero leaves the header', () => {
  const { component } = reviewPage({ toName: 1, toCheck: 0 });

  assert.equal(component.leftLabel(), '1 person to name');
});

test('a refused answer keeps the card, and reloads once something went through', async () => {
  const { component, alerts } = reviewPage({
    cards: [clusterCard('c1', 'f1', 'f2')],
    responses: { [BATCH]: batchDone, [`${API}/clusters/c1`]: new Error('Already in one of the photos') },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'f2');

  const settled = await component.pick(card, { kind: 'person', person: NOAH });

  assert.equal(settled, false);
  assert.deepEqual(Array.from(component.cards, (c) => c.key), ['c1']);
  assert.equal(alerts[0].message, 'Already in one of the photos');
  assert.equal(component.reloads, 1);
});

// What a batch answers when a face it names is gone since the page was drawn.
const goneFace = (uuid) => refusal(400, { uuids: [`Item ${uuid} does not exist or is out of your reach.`] });

test('a card naming a face gone since reads the list again, though nothing went through', async () => {
  const { component, alerts } = reviewPage({
    cards: [clusterCard('c1', 'f1', 'f2')],
    responses: { [BATCH]: goneFace('f2') },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'f2');

  const settled = await component.pick(card, { kind: 'person', person: NOAH });

  // Kept as it was, every answer on the card would be refused again.
  assert.equal(settled, false);
  assert.deepEqual(alerts.map((a) => [a.type, a.message]), [
    ['error', 'This changed in the meantime: the list now shows what is left'],
  ]);
  assert.equal(component.reloads, 1);
});

test('a new name no face of the card took keeps the card and the contact out of People', async () => {
  // Every face was skipped: settled, the card would leave with them still to review.
  const loose = { key: 'k1', kind: 'unassigned', guess: null, faces: faces('f1', 'f2') };
  const { component, requests, alerts } = reviewPage({
    cards: [loose],
    toName: 0,
    toCheck: 1,
    responses: {
      [BATCH]: (body) => ({
        changed: [],
        skipped: body.uuids.map((uuid) => ({ uuid, reason: 'unavailable' })),
        undo_token: null,
        cluster: null,
      }),
    },
  });

  const settled = await component.pick(component.cards[0], { kind: 'create', name: 'Léa' });

  assert.equal(settled, false);
  assert.deepEqual(requests.map((r) => [r.method, r.url]), [
    ['POST', PEOPLE], ['POST', BATCH], ['DELETE', `${PEOPLE}/p-new`],
  ]);
  assert.deepEqual(Array.from(component.cards, (c) => c.key), ['k1']);
  assert.equal(component.toCheck, 1);
  assert.deepEqual(alerts.map((a) => a.type), ['warning']);
  assert.equal(component.reloads, 1);
  assert.equal(component.saving, null);
});

test('a contact People refuses keeps the card as it was, with nothing to reload', async () => {
  const { component, requests, alerts } = reviewPage({
    cards: [clusterCard('c1', 'f1')],
    responses: { [PEOPLE]: new Error('No more room in People') },
  });

  const settled = await component.pick(component.cards[0], { kind: 'create', name: 'Léa' });

  assert.equal(settled, false);
  assert.deepEqual(requests.map((r) => r.url), [PEOPLE]);
  assert.equal(alerts[0].message, 'No more room in People');
  assert.equal(component.reloads, 0);
  assert.equal(component.saving, null);
});

test('a card asks the question its kind asks', () => {
  const { component } = reviewPage({
    cards: [
      { key: 'k', kind: 'check', guess: NINA, total: 3, faces: faces('f1', 'f2') },
      { ...clusterCard('c1', 'f3'), guess: NINA, photo_count: 4, total: 4 },
    ],
  });
  const [check, cluster] = component.cards;

  assert.equal(component.question(check), 'Is this Nina Petit?');
  assert.equal(component.guessLabel(check), "Yes, it's Nina Petit");
  assert.equal(component.guessHint(check), 'Confirms 2 faces');
  component.toggleExcluded(check, 'f2');
  assert.equal(component.guessHint(check), 'Confirms 1 face, takes 1 out');
  assert.equal(component.question(cluster), 'Who is this?');
  assert.equal(component.guessLabel(cluster), "It's Nina Petit");
});

const key = (k, extra = {}) => ({ key: k, code: '', altKey: false, shiftKey: false, preventDefault() { this.prevented = true; }, ...extra });

test('the first card has the keyboard when the page opens', () => {
  const { component } = reviewPage({ cards: [clusterCard('c1', 'f1'), clusterCard('c2', 'f2')] });

  assert.deepEqual({ ...component.focusRequest }, { key: 'c1', scroll: false });
});

test('enter answers with the guess and hands the keyboard to the next card', async () => {
  const { component, requests } = reviewPage({
    cards: [{ ...clusterCard('c1', 'f1'), guess: NINA }, clusterCard('c2', 'f2')],
  });
  const card = component.cards[0];
  component.focusCard(card);

  await component.onKeydown(card, key('Enter'));
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(requests.map((r) => r.body), [{ person: 'n' }]);
  assert.deepEqual({ ...component.focusRequest }, { key: 'c2', scroll: true });
});

test('enter without a guess opens the contacts instead of taking the first one', () => {
  const { component, requests } = reviewPage({ cards: [clusterCard('c1', 'f1')] });
  const card = component.cards[0];
  component.results = [NOAH];
  component.focusCard(card);

  component.onKeydown(card, key('Enter'));

  assert.equal(component.pickerOpen, true);
  assert.deepEqual(requests, []);
  component.onKeydown(card, key('Enter'));
  assert.deepEqual(requests.map((r) => r.body), [{ person: 'o' }]);
});

test('enter before the search answers names nobody', async () => {
  const { component, requests } = reviewPage({ cards: [clusterCard('c1', 'f1')] });
  const card = component.cards[0];
  await component.searchReviewNames();
  component.results = [NINA];
  component.typeName(card, 'Noah');
  clearTimeout(component._searchTimer);

  component.onKeydown(card, key('Enter'));
  assert.deepEqual(requests, []);

  // The search answered, with nobody: Enter takes what the list offers now.
  await component.searchReviewNames();
  await component.onKeydown(card, key('Enter'));
  assert.deepEqual(requests.map((r) => [r.method, r.url]).slice(0, 1), [['POST', PEOPLE]]);
});

test('enter before the search answers adds nobody to People either', async () => {
  // The contact may exist already: only the answer can tell.
  const { component, requests } = reviewPage({ cards: [clusterCard('c1', 'f1')] });
  const card = component.cards[0];
  await component.searchReviewNames();
  component.typeName(card, 'Noah');
  clearTimeout(component._searchTimer);

  component.onKeydown(card, key('Enter'));
  assert.deepEqual(requests, []);

  component.results = [NOAH];
  component._resultsFor = 'Noah';
  component.onKeydown(card, key('Enter'));
  assert.deepEqual(requests.map((r) => r.body), [{ person: 'o' }]);
});

test('a name cleared searches again, so enter is not left waiting', async () => {
  const { component, requests } = reviewPage({ cards: [clusterCard('c1', 'f1'), clusterCard('c2', 'f2')] });
  const [first, second] = component.cards;
  const settled = () => new Promise((resolve) => setTimeout(resolve, 5));
  await component.searchReviewNames();

  component.typeName(first, 'Noah');
  await component.searchReviewNames();
  component.closePicker();
  component.onKeydown(first, key('Escape'));
  await settled();
  component.results = [NOAH];
  component.openPicker(first);
  component.onKeydown(first, key('Enter'));
  assert.deepEqual(requests.map((r) => r.body), [{ person: 'o' }]);
  await settled();

  component.typeName(second, 'Nina');
  await component.searchReviewNames();
  await component.pick(second, { kind: 'person', person: NINA });
  assert.equal(component.query, '');
  await settled();
  assert.equal(component._resultsFor, '');
});

test('tab and shift+tab go from card to card, past the last one tab leaves the list', () => {
  const { component } = reviewPage({ cards: [clusterCard('c1', 'f1'), clusterCard('c2', 'f2')] });
  const [first, second] = component.cards;

  const forward = key('Tab');
  component.onKeydown(first, forward);
  assert.equal(forward.prevented, true);
  assert.equal(component.focusRequest.key, 'c2');
  component.onKeydown(second, key('Tab', { shiftKey: true }));
  assert.equal(component.focusRequest.key, 'c1');
  const out = key('Tab');
  component.onKeydown(second, out);
  assert.equal(out.prevented, undefined);
});

test('alt+h hides the card', async () => {
  const { component, requests } = reviewPage({ cards: [clusterCard('c1', 'f1'), clusterCard('c2', 'f2')] });

  await component.onKeydown(component.cards[0], key('˙', { altKey: true, code: 'KeyH' }));
  await new Promise((resolve) => setImmediate(resolve));

  assert.deepEqual(requests.map((r) => r.body), [{ is_hidden: true }]);
});

test('escape closes the contacts first, then clears the name', () => {
  const { component } = reviewPage({ cards: [clusterCard('c1', 'f1')] });
  const card = component.cards[0];
  component.typeName(card, 'Lé');
  clearTimeout(component._searchTimer);

  component.onKeydown(card, key('Escape'));
  assert.equal(component.pickerOpen, false);
  assert.equal(component.query, 'Lé');
  component.onKeydown(card, key('Escape'));
  assert.equal(component.query, '');
});

test('a face clicked hands the keyboard back to its card, and a mouse answer moves on', async () => {
  const { component } = reviewPage({ cards: [clusterCard('c1', 'f1', 'f2'), clusterCard('c2', 'f3')] });
  const card = component.cards[0];

  component.keepKeyboard(card);
  assert.deepEqual({ ...component.focusRequest }, { key: 'c1', scroll: false });
  await component.hideCard(card);
  assert.equal(component.focusRequest.key, 'c2');
});

test('the typed name belongs to the card whose field is in use', () => {
  const { component } = reviewPage({ cards: [clusterCard('c1', 'f1'), clusterCard('c2', 'f2')] });
  const [first, second] = component.cards;
  component.results = [NOAH];

  component.typeName(first, 'Léa');

  assert.deepEqual(Array.from(component.options(first), (o) => o.kind), ['person', 'create']);
  assert.deepEqual(Array.from(component.options(second), (o) => o.kind), ['person']);
  component.focusCard(second);
  assert.equal(component.query, '');
  assert.equal(component.isActive(second), true);
  clearTimeout(component._searchTimer);
});

// ── Face boards ─────────────────────────────────────

function board({ responses = {}, alerts = [] } = {}) {
  const requests = [];
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: { getElementById: () => null },
    getCSRFToken: () => 'token',
    location: { pathname: '/photos/people/p1/faces', search: '' },
    fetch: async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({ url, method: options.method, body });
      const answer = responses[url];
      const data = typeof answer === 'function' ? answer(body) : answer;
      return data && data.isReply ? data : reply(data);
    },
    AppAlert: {
      success: (message, options) => alerts.push({ type: 'success', message, options }),
      warning: (message) => alerts.push({ type: 'warning', message }),
      error: (message) => alerts.push({ type: 'error', message }),
    },
  });
  const component = { ...ctx.faceSelectionMixin(), settled: [] };
  component.facesSettled = (done, action) => component.settled.push([Array.from(done), action]);
  component.closeAssignDialog = () => {};
  component.$ajax = () => Promise.resolve();
  return { ctx, component, requests, alerts };
}

const action = (id, bulk = true) => ({ id, bulk });
const changed = (...uuids) => uuids.map((uuid) => ({ uuid }));
const skipped = (uuid, reason) => ({ uuid, reason });

test('the selection offers what every picked face offers, in the registry order', () => {
  const { ctx } = board();

  const offered = ctx.faceSelectionActions([
    [action('confirm'), action('assign'), action('reject'), action('hide')],
    [action('assign'), action('reject'), action('hide')],
    [action('assign'), action('hide'), action('reject')],
  ]);

  assert.deepEqual(Array.from(offered, (a) => a.id), ['assign', 'reject', 'hide']);
  assert.deepEqual(Array.from(ctx.faceSelectionActions([])), []);
});

test('the toast says what was done and why the rest was left', () => {
  const { ctx } = board();

  assert.equal(
    ctx.faceBatchMessage('assign', { changed: changed('a', 'b'), skipped: [] }, 'Nina'),
    '2 faces moved to Nina',
  );
  assert.equal(
    ctx.faceBatchMessage('split', { changed: changed('a'), skipped: [] }, 'someone new'),
    '1 face moved to someone new',
  );
  assert.equal(
    ctx.faceBatchMessage('hide', { changed: changed('a'), skipped: [skipped('b', 'already_in_photo')] }),
    '1 face hidden. 1 face left as it was: another face of their photo is already in that group',
  );
  assert.equal(
    ctx.faceBatchMessage('confirm', { changed: [], skipped: [skipped('a', 'unavailable'), skipped('b', 'already_in_photo')] }),
    '2 faces left as they were',
  );
});

test('shift picks every face between the last one picked and this one', () => {
  const { component } = board();
  component._faceUuids = () => ['a', 'b', 'c', 'd', 'e'];

  component.toggleFace('b');
  component.toggleFace('d', { shiftKey: true });

  assert.deepEqual(Array.from(component.selectedFaces), ['b', 'c', 'd']);
  component.toggleFace('c');
  assert.deepEqual(Array.from(component.selectedFaces), ['b', 'd']);
});

test('the actions are asked once per face, and the selection keeps the shared ones', async () => {
  const { component, requests } = board({
    responses: {
      [`${API}/faces/available-actions`]: (body) => Object.fromEntries(body.uuids.map((uuid) => [
        uuid, uuid === 'a' ? [action('confirm'), action('assign')] : [action('assign')],
      ])),
    },
  });

  component.selectedFaces = ['a', 'b'];
  await component._loadFaceActions();
  component.selectedFaces = ['a'];
  await component._loadFaceActions();

  assert.deepEqual(requests.map((r) => [r.url, r.body]), [
    [`${API}/faces/available-actions`, { uuids: ['a', 'b'] }],
  ]);
  assert.equal(component.faceAllows('confirm'), true);
  assert.equal(component.faceAllows('reject'), false);
});

test('a batch settles the changed faces, keeps the skipped ones picked and offers the undo', async () => {
  const alerts = [];
  const { component, requests } = board({
    alerts,
    responses: {
      [BATCH]: { changed: changed('a'), skipped: [skipped('b', 'already_in_photo')], undo_token: 'tok', cluster: null },
      [`${API}/faces/undo`]: changed('a'),
    },
  });
  component.selectedFaces = ['a', 'b'];

  await component.applyFaceBatch({ action: 'hide' });

  assert.deepEqual(requests[0].body, { action: 'hide', uuids: ['a', 'b'] });
  assert.deepEqual(component.settled, [[['a'], 'hide']]);
  assert.deepEqual(Array.from(component.selectedFaces), ['b']);
  assert.equal(alerts[0].type, 'success');
  assert.equal(alerts[0].options.actions[0].label, 'Undo');
});

test('a batch that changed nothing warns and offers no undo', async () => {
  const alerts = [];
  const { component } = board({
    alerts,
    responses: {
      [BATCH]: { changed: [], skipped: [skipped('a', 'unavailable')], undo_token: null, cluster: null },
    },
  });
  component.selectedFaces = ['a'];

  await component.applyFaceBatch({ action: 'confirm' });

  assert.deepEqual(component.settled, []);
  assert.equal(alerts[0].type, 'warning');
});

test('the undo of a batch counts the faces the server put back', async () => {
  const alerts = [];
  const { component, requests } = board({
    alerts,
    responses: {
      [BATCH]: { changed: changed('a', 'b'), skipped: [], undo_token: 'tok', cluster: null },
      [`${API}/faces/undo`]: changed('a', 'b'),
    },
  });
  component.selectedFaces = ['a', 'b'];
  await component.applyFaceBatch({ action: 'hide' });

  await alerts[0].options.actions[0].onClick().catch(() => {});

  assert.deepEqual(requests.at(-1), { url: `${API}/faces/undo`, method: 'POST', body: { token: 'tok' } });
  assert.equal(alerts[1].message, '2 faces put back');
});

test('moving faces to a contact or to an unnamed person says which in the batch data', async () => {
  const { component, requests } = board({
    responses: { [BATCH]: { changed: changed('a'), skipped: [], undo_token: 't', cluster: null } },
  });
  component.selectedFaces = ['a', 'b'];

  await component.assignToPerson({ uuid: 'p-nina', name: 'Nina' });
  await component.assignToCluster({ uuid: 'c-unnamed' });

  assert.deepEqual(requests.map((r) => r.body), [
    { action: 'assign', uuids: ['a', 'b'], data: { person: 'p-nina' } },
    { action: 'assign', uuids: ['b'], data: { cluster: 'c-unnamed' } },
  ]);
});

test('someone new with no name yet starts a cluster of the picked faces', async () => {
  const alerts = [];
  const { component, requests } = board({
    alerts,
    responses: {
      [BATCH]: { changed: changed('a', 'b'), skipped: [], undo_token: 't', cluster: { uuid: 'c-new' } },
    },
  });
  component.selectedFaces = ['a', 'b'];

  await component.assignToSomeoneNew();

  assert.deepEqual(requests.map((r) => r.body), [{ action: 'split', uuids: ['a', 'b'] }]);
  assert.equal(alerts[0].message, '2 faces moved to someone new');
});

test('assigning to a new name adds the contact, moves the picked faces, then gives the cover', async () => {
  const alerts = [];
  const { component, requests } = board({
    alerts,
    responses: {
      [PEOPLE]: (body) => ({ uuid: 'p-lea', display_name: body.display_name }),
      [BATCH]: {
        changed: [{ uuid: 'a', cluster: { uuid: 'c-lea' } }], skipped: [], undo_token: 't', cluster: null,
      },
    },
  });
  component.selectedFaces = ['a'];
  component.assignDialog.query = '  Léa ';

  await component.assignToNewPerson();

  assert.deepEqual(requests.map((r) => [r.url, r.body]), [
    [PEOPLE, { display_name: 'Léa' }],
    [BATCH, { action: 'assign', uuids: ['a'], data: { person: 'p-lea' } }],
    [`${API}/clusters/c-lea/use-cover-as-avatar`, null],
  ]);
  assert.equal(alerts[0].message, '1 face moved to Léa');
});

test('a new name whose faces all stayed put leaves no contact behind', async () => {
  const { component, requests } = board({
    responses: {
      [PEOPLE]: { uuid: 'p-lea', display_name: 'Léa' },
      [BATCH]: { changed: [], skipped: [skipped('a', 'unavailable')], undo_token: null, cluster: null },
    },
  });
  component.selectedFaces = ['a'];
  component.assignDialog.query = 'Léa';

  await component.assignToNewPerson();

  assert.deepEqual(requests.map((r) => [r.method, r.url]), [
    ['POST', PEOPLE], ['POST', BATCH], ['DELETE', `${PEOPLE}/p-lea`],
  ]);
});

test('a new name whose batch is refused leaves no contact behind, and says why once', async () => {
  const alerts = [];
  const { component, requests } = board({
    alerts,
    responses: {
      [PEOPLE]: { uuid: 'p-lea', display_name: 'Léa' },
      [BATCH]: refusal(400, { uuids: ['Item a does not exist or is out of your reach.'] }),
    },
  });
  component.selectedFaces = ['a'];
  component.assignDialog.query = 'Léa';

  await component.assignToNewPerson();

  assert.deepEqual(requests.map((r) => [r.method, r.url]), [
    ['POST', PEOPLE], ['POST', BATCH], ['DELETE', `${PEOPLE}/p-lea`],
  ]);
  assert.deepEqual(alerts.map((a) => a.type), ['error']);
});

test('a new name with no face picked adds no contact', async () => {
  const { component, requests } = board();
  component.assignDialog.query = 'Léa';

  await component.assignToNewPerson();

  assert.deepEqual(requests, []);
});

test('a contact People refuses moves no face and says why', async () => {
  const alerts = [];
  const { component, requests } = board({
    alerts,
    responses: { [PEOPLE]: refusal(400, { detail: 'No more room in People' }) },
  });
  component.selectedFaces = ['a'];
  component.assignDialog.query = 'Léa';

  await component.assignToNewPerson();

  assert.deepEqual(requests.map((r) => r.url), [PEOPLE]);
  assert.deepEqual(alerts.map((a) => [a.type, a.message]), [['error', 'No more room in People']]);
});

test('a batch refused for its data says why, wherever the message sits', async () => {
  const alerts = [];
  const { component } = board({
    alerts,
    responses: { [BATCH]: refusal(400, { data: { person: ['This item does not exist or is out of your reach.'] } }) },
  });
  component.selectedFaces = ['a'];

  const result = await component.assignToPerson({ uuid: 'p-gone', name: 'Gone' });

  assert.equal(result, null);
  assert.deepEqual(alerts.map((a) => [a.type, a.message]), [
    ['error', 'This item does not exist or is out of your reach.'],
  ]);
  assert.equal(component.faceBusy, false);
  assert.deepEqual(Array.from(component.selectedFaces), ['a']);
});

test('a selection naming a face gone since reads the board again, and says so in words', async () => {
  const alerts = [];
  const { component } = board({
    alerts,
    responses: { [BATCH]: refusal(400, { uuids: ['Item b does not exist or is out of your reach.'] }) },
  });
  const reloads = [];
  component.$ajax = (url, opts) => { reloads.push([url, Array.from(opts.targets)]); return Promise.resolve(); };
  component.selectedFaces = ['a', 'b'];

  const result = await component.applyFaceBatch({ action: 'confirm' });

  assert.equal(result, null);
  assert.deepEqual(alerts.map((a) => [a.type, a.message]), [
    ['error', 'Some of these faces changed in the meantime: the page now shows them as they are'],
  ]);
  assert.deepEqual(reloads, [['/photos/people/p1/faces', ['photos-nav', 'photos-content']]]);
  assert.deepEqual(Array.from(component.selectedFaces), []);
  assert.equal(component.faceBusy, false);
});

test('"Move to..." lists the contacts and the visible people nobody named', async () => {
  const { ctx, requests } = api((url) => (url.includes('/persons') ? [NINA] : [BOB]), { document: DIALOGS });
  const component = { ...ctx.faceSelectionMixin() };

  await component.openAssignDialog();

  assert.deepEqual(requests.map(([, url]) => url), [
    `${API}/persons?include_contacts=true`,
    `${API}/clusters?hidden=false&person=none&${PAGE}`,
  ]);
  assert.deepEqual(Array.from(component.assignDialog.results, (p) => p.uuid), ['n']);
  assert.deepEqual(Array.from(component.assignDialog.clusters, (c) => c.uuid), ['b']);
  assert.equal(component.assignDialog.loading, false);
});

function plainBoard(data, options) {
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: { getElementById: (id) => (id === 'board-data' ? { textContent: JSON.stringify(data) } : null) },
  });
  const component = ctx.faceBoard('board-data', options);
  component.$watch = () => {};
  component.init();
  return component;
}

test('a board lets corrected faces go', () => {
  const component = plainBoard({ total: 3, faces: [{ uuid: 'a' }, { uuid: 'b' }, { uuid: 'c' }] });

  component.facesSettled(['b'], 'unhide');

  assert.deepEqual(Array.from(component.faces, (f) => f.uuid), ['a', 'c']);
  assert.equal(component.total, 2);
});

test('on a person\'s board, a confirmed face stays and shows as confirmed', () => {
  const component = plainBoard({ total: 2, faces: [{ uuid: 'a', assignment: 'auto' }, { uuid: 'b', assignment: 'auto' }] }, { stays: ['confirm'] });

  component.facesSettled(['a'], 'confirm');

  assert.deepEqual(Array.from(component.faces, (f) => f.assignment), ['confirmed', 'auto']);
  assert.equal(component.total, 2);
});

// A board of the faces `uuids`.
function menuBoard(uuids) {
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: {
      getElementById: (id) => (id === 'board-data'
        ? { textContent: JSON.stringify({ total: uuids.length, faces: uuids.map((uuid) => ({ uuid })) }) }
        : null),
    },
  });
  const component = ctx.faceBoard('board-data');
  component.$watch = () => {};
  component.init();
  return { component };
}

test('a right-click on a face outside the selection picks it alone', () => {
  const { component } = menuBoard(['a', 'b', 'c']);
  component.toggleFace('a');
  component.toggleFace('b');

  component.openFaceMenu({ clientX: 990, clientY: 790 }, { uuid: 'c' });

  assert.deepEqual(Array.from(component.selectedFaces), ['c']);
  assert.equal(component.faceMenu.open, true);
  assert.equal(component.faceMenuFace().uuid, 'c');
  // The cursor as it is: the panel keeps itself inside the window.
  assert.equal(component.faceMenu.x, 990);
  assert.equal(component.faceMenu.y, 790);
});

test('a right-click on a face of a multiple selection speaks for all of it', () => {
  const { component } = menuBoard(['a', 'b', 'c']);
  component.toggleFace('a');
  component.toggleFace('b');

  component.openFaceMenu({ clientX: 10, clientY: 10 }, { uuid: 'b' });

  assert.deepEqual(Array.from(component.selectedFaces), ['a', 'b']);
  assert.equal(component.faceMenuFace(), null);
});

test('the menu of one face opens its photo and closes', () => {
  const { component } = menuBoard(['a']);
  const opened = [];
  component.openFacePhoto = (face) => opened.push(face.uuid);
  component.openFaceMenu({ clientX: 10, clientY: 10 }, { uuid: 'a' });

  component.openFaceMenuPhoto();

  assert.deepEqual(opened, ['a']);
  assert.equal(component.faceMenu.open, false);
});

// A board whose menu opens from the tile `a`, focus starting `inMenu` or not.
function focusBoard(inMenu) {
  const focused = [];
  const opener = { focus: () => focused.push('tile') };
  const row = { offsetParent: {}, focus: () => focused.push('row') };
  const panel = {
    querySelectorAll: () => [row],
    querySelector: () => null,
    contains: (el) => el === row,
  };
  const document = {
    activeElement: null,
    getElementById: (id) => {
      if (id === 'photos-face-menu') return panel;
      if (id === 'board-data') return { textContent: JSON.stringify({ total: 1, faces: [{ uuid: 'a' }] }) };
      return null;
    },
  };
  const ctx = loadScripts([...API_ERRORS, FACES_JS], { document });
  const component = ctx.faceBoard('board-data');
  component.$watch = () => {};
  component.$nextTick = (fn) => fn();
  component.init();
  const tile = { querySelector: () => opener };
  component.openFaceMenu({ clientX: 10, clientY: 10, target: { closest: () => tile } }, { uuid: 'a' });
  document.activeElement = inMenu ? row : { elsewhere: true };
  return { component, focused };
}

test('the menu takes the focus, and gives it back to its tile on close', () => {
  const { component, focused } = focusBoard(true);

  component.closeFaceMenu();

  assert.deepEqual(focused, ['row', 'tile']);
});

test('a click outside the menu keeps the focus it gave', () => {
  const { component, focused } = focusBoard(false);

  component.closeFaceMenu();

  assert.deepEqual(focused, ['row']);
});

test('a moment of a video reads the way its player shows it', () => {
  const ctx = loadScripts([...API_ERRORS, FACES_JS]);

  assert.equal(ctx.faceTimeLabel(0), '0:00');
  assert.equal(ctx.faceTimeLabel(42.7), '0:42');
  assert.equal(ctx.faceTimeLabel(725), '12:05');
  assert.equal(ctx.faceTimeLabel(3725), '1:02:05');
});

// A face of the named cluster `lea`, `months` old on the photo.
function agedFace(months, cluster = 'lea') {
  return { cluster: { uuid: cluster }, person_age_months: months };
}

function namedDialog() {
  const component = mixin();
  component.facesDialog.clusters = [{ uuid: 'lea', person: { uuid: 'p', name: 'Léa' } }];
  return component;
}

test("a face's age reads in months for a baby, then in years", () => {
  const component = namedDialog();

  assert.equal(component.faceAge(agedFace(null)), '');
  assert.equal(component.faceAge(agedFace(0)), 'Less than a month');
  assert.equal(component.faceAge(agedFace(1)), '1 month');
  assert.equal(component.faceAge(agedFace(23)), '23 months');
  assert.equal(component.faceAge(agedFace(24)), '2 years');
  assert.equal(component.faceAge(agedFace(47)), '3 years');
});

test('no age beside a face whose row shows no name', () => {
  const component = namedDialog();
  component.facesDialog.clusters.push({ uuid: 'unnamed', person: null });

  // A cluster hidden from People is in none of the dialog's clusters: "Hidden person".
  assert.equal(component.faceAge(agedFace(47, 'hidden')), '');
  assert.equal(component.faceAge(agedFace(47, 'unnamed')), '');
  assert.equal(component.faceAge({ cluster: null, person_age_months: 47 }), '');
});

function viewerEvents() {
  const events = [];
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: { getElementById: () => ({ close() {} }) },
    CustomEvent: class {
      constructor(type, init) {
        this.type = type;
        this.detail = init.detail;
      }
    },
    dispatchEvent: (event) => events.push({ event: event.type, ...event.detail }),
  });
  return { faces: ctx.photosFacesMixin(), board: ctx.faceSelectionMixin(), events };
}

test('a face of a video opens the video at the moment it was seen', () => {
  const { board: tiles, events } = viewerEvents();

  // A tile is what the page embeds, not a face of the API: it names its file.
  tiles.openFacePhoto({ file: 'v', file_name: 'beach.mp4', file_type: 'mp4', timestamp: 42.5 });
  tiles.openFacePhoto({ file: 'p', file_name: 'beach.jpg', file_type: 'jpeg', timestamp: null });

  assert.deepEqual(events, [
    { event: 'open-file-viewer', uuid: 'v', name: 'beach.mp4', type: 'mp4', at: 42.5 },
    { event: 'open-file-viewer', uuid: 'p', name: 'beach.jpg', type: 'jpeg', at: null },
  ]);
});

test('"People in this video" plays the video from where a face was seen', () => {
  const { faces: dialog, events } = viewerEvents();
  dialog.facesDialog.photo = { uuid: 'v', name: 'beach.mp4', type: 'mp4', mediaType: 'video' };
  const seen = { uuid: 'f', timestamp: 65 };

  assert.equal(dialog.facesDialogIsVideo(), true);
  assert.equal(dialog.faceTime(seen), '1:05');
  dialog.watchFace(seen);

  assert.deepEqual(events, [
    { event: 'open-file-viewer', uuid: 'v', name: 'beach.mp4', type: 'mp4', at: 65 },
  ]);
});

test('a photo\'s faces have no moment', () => {
  const dialog = mixin();
  dialog.facesDialog.photo = { uuid: 'p', name: 'beach.jpg', type: 'jpeg', mediaType: 'photo' };

  assert.equal(dialog.facesDialogIsVideo(), false);
  assert.equal(dialog.faceTime({ uuid: 'f', timestamp: null }), '');
});

test('a merge candidate for a named person stands for every cluster of theirs', () => {
  const { ctx } = api();
  const nina = { uuid: 'p-nina', name: 'Nina' };
  const clusters = [
    { uuid: 'nina-big', person: nina, photo_count: 9 },
    { uuid: 'u1', person: null, photo_count: 5 },
    { uuid: 'nina-small', person: nina, photo_count: 6 },
  ];

  const candidates = ctx.mergeCandidates(clusters, { uuid: 't', person: null });

  assert.deepEqual(Array.from(candidates[0].members), ['nina-big', 'nina-small']);
  assert.equal(candidates[0].photo_count, 15);
  assert.deepEqual(Array.from(candidates[1].members), ['u1']);
  assert.equal(candidates[1].photo_count, 5);
  // A picked card finds its candidate through any of its clusters.
  assert.equal(ctx.candidateForCard(candidates, { clusters: ['nina-small'] }).uuid, 'nina-big');
  assert.equal(ctx.candidateForCard(candidates, { clusters: ['gone'] }), null);
});

test('picked cards merge into the first named one, else the first picked', () => {
  const { ctx } = api();
  const unnamed = { clusters: ['u1'], person: null };
  const ann = { clusters: ['a1'], person: ANN };
  const bea = { clusters: ['b1'], person: BEA };

  assert.equal(ctx.mergeKeeper([unnamed, ann, bea]), ann);
  assert.equal(ctx.mergeKeeper([unnamed, { clusters: ['u2'], person: null }]), unnamed);
  assert.equal(ctx.mergeKeeper([]), null);
});

test('picking People cards toggles them, and stopping forgets them', () => {
  const people = mixin();

  people.startPickingPeople();
  people.togglePeopleCard('a1,a2');
  people.togglePeopleCard('u1');
  people.togglePeopleCard('a1,a2');

  assert.equal(people.peoplePicking, true);
  assert.deepEqual(Array.from(people.peoplePicked), ['u1']);
  people.stopPickingPeople();
  assert.equal(people.peoplePicking, false);
  assert.deepEqual(Array.from(people.peoplePicked), []);
});

test('a batch toast offers Undo when something changed, nothing otherwise', () => {
  const { ctx } = api();

  assert.deepEqual(Array.from(ctx.faceBatchActions(['tok']), (a) => a.label), ['Undo']);
  assert.deepEqual(Array.from(ctx.faceBatchActions([])), []);
});

// ── People found by their body ──────────────────────

const APPEARANCES = `${API}/appearances/batch`;
const appearancesDone = (body) => ({
  changed: body.uuids.map((uuid) => ({ uuid })),
  skipped: [],
  undo_token: `t-${body.action}`,
});
const outfitCard = (...uuids) => ({ key: 'outfit-n', kind: 'outfit', guess: NINA, faces: faces(...uuids), total: uuids.length });

test('an outfit card asks about the person the clothes suggest', () => {
  const { component } = reviewPage({ cards: [outfitCard('a1', 'a2')] });
  const card = component.cards[0];

  assert.equal(component.question(card), 'Is this Nina Petit?');
  assert.equal(component.subtitle(card), '2 people wearing their clothes on photos taken the same day');
  assert.equal(component.guessLabel(card), "Yes, it's Nina Petit");
  assert.equal(component.guessHint(card), 'Confirms 2 people');
});

test('saying yes to an outfit card confirms the people kept and sets the others apart', async () => {
  const { component, requests, alerts } = reviewPage({
    cards: [outfitCard('a1', 'a2')],
    responses: { [APPEARANCES]: appearancesDone },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'a2');

  await component.pickGuess(card);

  assert.deepEqual(requests.map((r) => [r.url, r.body]), [
    [APPEARANCES, { action: 'confirm', uuids: ['a1'], data: { person: 'n' } }],
    [APPEARANCES, { action: 'reject', uuids: ['a2'], data: { person: 'n' } }],
  ]);
  assert.equal(alerts[0].message, '1 person confirmed');
  assert.equal(alerts[0].options.actions.length, 1);
});

test('an outfit card puts the people kept with another contact, and offers no new one', async () => {
  const { component, requests } = reviewPage({
    cards: [outfitCard('a1')],
    responses: { [APPEARANCES]: appearancesDone },
  });
  const card = component.cards[0];
  component.typeName(card, 'Léa');

  assert.deepEqual(Array.from(component.options(card), (o) => o.kind), []);
  assert.equal(component.noOptionsLabel(card), 'Nobody with a face in your photos has this name.');
  await component.pick(card, { kind: 'person', person: NOAH });

  assert.deepEqual(requests.map((r) => r.body), [{ action: 'assign', uuids: ['a1'], data: { person: 'o' } }]);
  clearTimeout(component._searchTimer);
});

test('hiding an outfit card hides its people', async () => {
  const { component, requests, alerts } = reviewPage({
    cards: [outfitCard('a1', 'a2')],
    responses: { [APPEARANCES]: appearancesDone },
  });

  await component.hideCard(component.cards[0]);

  assert.deepEqual(requests.map((r) => r.body), [{ action: 'hide', uuids: ['a1', 'a2'] }]);
  assert.equal(alerts[0].message, '2 people hidden');
});

test('the undo of an outfit answer goes to the appearances, last batch first', async () => {
  const { component, requests, alerts, events } = reviewPage({
    cards: [outfitCard('a1', 'a2')],
    // Each undo answers the appearances it put back.
    responses: { [APPEARANCES]: appearancesDone, [`${API}/appearances/undo`]: [{ uuid: 'a' }] },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'a2');
  await component.pickGuess(card);
  requests.length = 0;

  await alerts[0].options.actions[0].onClick();

  assert.deepEqual(requests.map((r) => [r.url, r.body]), [
    [`${API}/appearances/undo`, { token: 't-reject' }],
    [`${API}/appearances/undo`, { token: 't-confirm' }],
  ]);
  assert.equal(alerts.at(-1).message, '2 people put back');
  assert.deepEqual(events, ['photos-faces-changed']);
});

test('an outfit answer says why people were left as they were', () => {
  const { ctx } = reviewPage();

  assert.equal(
    ctx.outfitMessage('assign', { changed: [], skipped: [skipped('a', 'no_face')] }, 'Noah'),
    '1 person left as they were: no photo shows their face yet',
  );
  assert.equal(
    ctx.outfitMessage('confirm', { changed: changed('a'), skipped: [skipped('b', 'already_in_photo')] }),
    '1 person confirmed. 1 person set apart: they are already in that photo',
  );
  assert.equal(
    ctx.outfitMessage('assign', { changed: [], skipped: [skipped('a', 'already_in_photo')] }, 'Noah'),
    '1 person set apart: they are already in that photo',
  );
  assert.equal(
    ctx.outfitMessage('confirm', {
      changed: [],
      skipped: [skipped('a', 'already_in_photo'), skipped('b', 'unavailable')],
    }),
    '1 person set apart: they are already in that photo. 1 person left as they were',
  );
});

test('an outfit card offers only the contacts with a face in the library', () => {
  const { component } = reviewPage({ cards: [outfitCard('a1')] });
  const card = component.cards[0];
  component.results = [{ ...NOAH, photo_count: 3 }, { uuid: 'x', name: 'No face', photo_count: 0 }];

  assert.deepEqual(Array.from(component.otherOptions(card), (o) => o.person.uuid), ['o']);
});

const silhouetteCard = (guess, ...uuids) => ({
  key: 'silhouette-1',
  kind: 'silhouette',
  guess,
  folder: 'Holidays',
  alone: true,
  faces: faces(...uuids),
  total: uuids.length,
});

test('a silhouette card asks about the person of its folder, or who they are', () => {
  const { component } = reviewPage({ cards: [silhouetteCard(NINA, 'a1', 'a2'), silhouetteCard(null, 'b1')] });
  const [guessed, unknown] = component.cards;

  assert.equal(component.question(guessed), 'Is this Nina Petit?');
  assert.equal(component.subtitle(guessed), '2 people alone in their photo in Holidays, dressed like Nina Petit there');
  assert.equal(component.guessHint(guessed), 'Puts 2 people with them');
  assert.equal(component.question(unknown), 'Who is this?');
  assert.equal(component.subtitle(unknown), '1 person alone in their photo in Holidays, without their face');
  assert.equal(
    component.subtitle({ ...unknown, alone: false, folder: null, total: 3 }),
    '3 people dressed alike at the top of your files, without their face',
  );
});

test('saying yes to a silhouette card puts the people kept with its person, and the others never as them', async () => {
  const { component, requests, alerts } = reviewPage({
    cards: [silhouetteCard(NINA, 'a1', 'a2')],
    responses: { [APPEARANCES]: appearancesDone },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'a2');

  await component.pickGuess(card);

  assert.deepEqual(requests.map((r) => [r.url, r.body]), [
    [APPEARANCES, { action: 'assign', uuids: ['a1'], data: { person: 'n' } }],
    [APPEARANCES, { action: 'reject', uuids: ['a2'], data: { person: 'n' } }],
  ]);
  assert.equal(alerts[0].message, '1 person put with Nina Petit');
});

test('none of a silhouette card being its person only says so', async () => {
  const { component, requests } = reviewPage({
    cards: [silhouetteCard(NINA, 'a1')],
    responses: { [APPEARANCES]: appearancesDone },
  });
  const card = component.cards[0];
  component.toggleExcluded(card, 'a1');

  assert.equal(component.guessLabel(card), 'None of them is Nina Petit');
  await component.pickGuess(card);

  assert.deepEqual(requests.map((r) => r.body), [{ action: 'reject', uuids: ['a1'], data: { person: 'n' } }]);
});

test('a silhouette card puts its people with any contact with a face, and leaves those left out alone', async () => {
  const { component, requests } = reviewPage({
    cards: [silhouetteCard(null, 'a1', 'a2')],
    responses: { [APPEARANCES]: appearancesDone },
  });
  const card = component.cards[0];
  component.results = [{ ...NOAH, photo_count: 3 }, { uuid: 'x', name: 'No face', photo_count: 0 }];
  component.toggleExcluded(card, 'a2');

  assert.deepEqual(Array.from(component.otherOptions(card), (o) => o.person.uuid), ['o']);
  await component.pick(card, { kind: 'person', person: NOAH });

  assert.deepEqual(requests.map((r) => r.body), [{ action: 'assign', uuids: ['a1'], data: { person: 'o' } }]);
});

function silhouettePage({ faces: tiles = [], total = tiles.length, responses = {}, alerts = [] } = {}) {
  const requests = [];
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: {
      getElementById: (id) => (id === 'silhouettes-data'
        ? { textContent: JSON.stringify({ faces: tiles, total }) }
        : { showModal() {}, close() {} }),
    },
    getCSRFToken: () => 'token',
    location: { pathname: '/photos/people/silhouettes', search: '?person=n' },
    fetch: async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({ url, body });
      const answer = responses[url];
      const data = typeof answer === 'function' ? answer(body) : answer;
      return data && data.isReply ? data : reply(data);
    },
    AppAlert: {
      success: (message, options) => alerts.push({ level: 'success', message, options }),
      warning: (message, options) => alerts.push({ level: 'warning', message, options }),
      error: (message) => alerts.push({ level: 'error', message }),
    },
  });
  const component = ctx.silhouetteBoard('silhouettes-data', { uuid: 'n', name: 'Nina Petit' });
  component.$watch = () => {};
  component.$ajax = (url) => requests.push({ url, ajax: true });
  component.init();
  return { component, requests, alerts };
}

test('silhouettes naming one gone since read the board again, and say so in words', async () => {
  const { component, requests, alerts } = silhouettePage({
    faces: faces('a1', 'a2'),
    responses: { [APPEARANCES]: goneFace('a2') },
  });
  component.toggleFace('a1');
  component.toggleFace('a2');

  await component.hideSilhouettes();

  assert.deepEqual(alerts.map((a) => [a.level, a.message]), [
    ['error', 'Some of these people changed in the meantime: the page now shows them as they are'],
  ]);
  assert.deepEqual(requests.filter((r) => r.ajax).map((r) => r.url), ['/photos/people/silhouettes?person=n']);
  assert.deepEqual(Array.from(component.selectedFaces), []);
});

test('a person\'s silhouettes taken out of them leave the board', async () => {
  const { component, requests, alerts } = silhouettePage({
    faces: faces('a1', 'a2'),
    responses: { [APPEARANCES]: appearancesDone },
  });
  component.toggleFace('a1');

  await component.rejectSilhouettes();

  assert.deepEqual(requests.map((r) => r.body), [{ action: 'reject', uuids: ['a1'], data: { person: 'n' } }]);
  assert.deepEqual(Array.from(component.faces, (f) => f.uuid), ['a2']);
  assert.equal(component.total, 1);
  assert.equal(alerts[0].message, '1 person set apart');
});

test('a person\'s silhouettes are hidden without naming anyone, or put with someone else', async () => {
  const { component, requests, alerts } = silhouettePage({
    faces: faces('a1', 'a2', 'a3'),
    responses: { [APPEARANCES]: appearancesDone },
  });

  component.toggleFace('a1');
  await component.hideSilhouettes();
  component.toggleFace('a2');
  await component.assignSilhouettes({ uuid: 'o', name: 'Noah' });

  assert.deepEqual(requests.map((r) => r.body), [
    { action: 'hide', uuids: ['a1'] },
    { action: 'assign', uuids: ['a2'], data: { person: 'o' } },
  ]);
  assert.deepEqual(alerts.map((a) => a.message), ['1 person hidden', '1 person put with Noah']);
  assert.deepEqual(Array.from(component.faces, (f) => f.uuid), ['a3']);
  // The toast's undo is the token the batch answered.
  assert.equal(alerts[1].options.actions[0].label, 'Undo');
});

test('a person\'s silhouettes move only to contacts with a face, never to them again', () => {
  const { component } = silhouettePage({ faces: faces('a1') });
  component.assignDialog.results = [
    { uuid: 'n', name: 'Nina Petit', photo_count: 4 },
    { uuid: 'o', name: 'Noah', photo_count: 3 },
    { uuid: 'x', name: 'No face', photo_count: 0 },
  ];

  assert.deepEqual(Array.from(component.silhouetteAssignOptions(), (p) => p.uuid), ['o']);
});

test('looking for new faces reloads the queue once, however often it is tapped', async () => {
  const { component } = reviewPage({ cards: [clusterCard('c1', 'f1')] });
  let finish;
  component.$ajax = () => {
    component.reloads += 1;
    return new Promise((resolve) => { finish = resolve; });
  };

  const first = component.refresh();
  assert.equal(component.refreshing, true);
  await component.refresh();
  finish();
  await first;

  assert.equal(component.reloads, 1);
  assert.equal(component.refreshing, false);
});

test('looking for new faces waits for the card being settled', async () => {
  const { component } = reviewPage({ cards: [clusterCard('c1', 'f1')] });
  component.saving = 'c1';

  await component.refresh();

  assert.equal(component.reloads, 0);
  assert.equal(component.refreshing, false);
});

function facesSettingWriter(answer) {
  const requests = [];
  const errors = [];
  const ctx = loadScripts([...API_ERRORS, 'workspace/core/static/core/js/user_settings.js', FACES_JS], {
    document: { getElementById: () => null },
    getCSRFToken: () => 't',
    fetch: (url, opts) => {
      requests.push([url, opts.method, opts.body]);
      return Promise.resolve(answer);
    },
    AppAlert: { error: (message) => errors.push(message) },
  });
  const setting = ctx.photosFacesMixin();
  setting.reloads = [];
  setting.$ajax = (url) => { setting.reloads.push(url); return Promise.resolve(); };
  return { faces: setting, requests, errors };
}

test('turning face grouping on writes the photos setting, then shows the People page', async () => {
  const { faces: setting, requests, errors } = facesSettingWriter({ ok: true, status: 200, json: async () => ({}) });

  await setting.setFacesEnabled(true);

  assert.deepEqual(requests, [['/api/v1/settings/photos/faces_enabled', 'PUT', '{"value":true}']]);
  assert.deepEqual(setting.reloads, ['/photos/people']);
  assert.deepEqual(errors, []);
  assert.equal(setting.facesSaving, false);
});

test('a refused face grouping write says so and reloads nothing', async () => {
  const { faces: setting, errors } = facesSettingWriter({ ok: false, status: 400, json: async () => ({}) });

  await setting.setFacesEnabled(true);

  assert.deepEqual(setting.reloads, []);
  assert.equal(errors.length, 1);
  assert.equal(setting.facesSaving, false);
});

// French: 0 and 1 take the singular, a round million the "de" form.
function frenchNgettext(singular, plural, count) {
  return count === 0 || count === 1 ? singular : plural;
}

test('counted labels follow the language\'s plural rules, not count === 1', () => {
  const ctx = loadScripts([...API_ERRORS, FACES_JS], {
    document: { getElementById: () => null },
    ngettext: frenchNgettext,
  });
  const labels = ctx.photosCountLabels;

  assert.equal(labels.photos(0), '0 photo');
  assert.equal(labels.photos(1), '1 photo');
  assert.equal(labels.photos(4), '4 photos');
  assert.equal(labels.faces(0), '0 face');
  assert.equal(labels.silhouettes(2), '2 silhouettes');
  assert.equal(labels.unnamedPerson(1), 'Unnamed person with 1 photo');
  assert.equal(labels.unnamedPerson(3), 'Unnamed person with 3 photos');
  assert.equal(
    labels.unnamedPersonTaken(1),
    'Unnamed person with 1 photo, the same person as another face here',
  );
  assert.equal(labels.moreFaces(1), '1 more face of this group, closer to the rest, goes with the answer.');
  assert.equal(labels.moreFaces(5), '5 more faces of this group, closer to the rest, go with the answer.');
});
