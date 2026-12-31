const assert = require('node:assert');
const { test } = require('node:test');
const { loadScripts } = require('../../../common/tests/js/loader');

// A fetch answering from `routes` ("METHOD url" -> body), recording every
// request. One whose key is in `held` waits for its `release()`.
function fakeFetch(routes, requests = [], { failing = [], held = new Map() } = {}) {
  return async (url, opts = {}) => {
    const method = opts.method || 'GET';
    requests.push([method, url, opts.body ? JSON.parse(opts.body) : undefined]);
    const key = `${method} ${url}`;
    const ok = !failing.includes(key);
    const body = routes[key];
    if (held.has(key)) await held.get(key).promise;
    return { ok, status: ok ? 200 : 500, json: () => Promise.resolve(body) };
  };
}

// As the page embeds them (photos/services/album_sharing.py).
const ROLES = [
  { value: 'viewer', label: 'Viewer', hint: 'Browses the album' },
  { value: 'contributor', label: 'Contributor', hint: 'Also adds their own photos, and removes them' },
  { value: 'manager', label: 'Manager', hint: 'Also edits the album, its members and its links' },
];

const ALBUM_URL = '/api/v1/photos/albums/al1';
const SHARES_URL = '/api/v1/photos/albums/shares';

// The album and its shares, as the API answers them.
const ALBUM = {
  uuid: 'al1',
  title: 'Trip',
  owner: { id: 1, username: 'owner', first_name: 'Olive', last_name: 'O', avatar_url: null },
  group: null,
  allow_download: true,
};
const BOB_SHARE = {
  uuid: 's-bob',
  role: 'contributor',
  user: { id: 2, username: 'bob', first_name: 'Bob', last_name: 'B', avatar_url: null },
  group: null,
  project: null,
};

function modal(routes = {}, { failing = [], held } = {}) {
  const requests = [];
  const alerts = [];
  const events = [];
  const copied = [];
  const served = {
    [`GET ${ALBUM_URL}`]: ALBUM,
    [`GET ${ALBUM_URL}/shares`]: [BOB_SHARE],
    'GET /api/v1/groups': [{ id: 7, name: 'Team' }, { id: 8, name: 'Family' }],
    [`GET ${ALBUM_URL}/links`]: [],
    ...routes,
  };
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const ctx = loadScripts([
    'workspace/common/static/ui/js/uuid.js',
    'workspace/common/static/ui/js/api_errors.js',
    'workspace/common/static/ui/js/latest_only.js',
    'workspace/files/ui/static/files/ui/js/share_modal.js',
    'workspace/photos/ui/static/photos/ui/js/album_share.js',
  ], {
    fetch: fakeFetch(served, requests, { failing, held }),
    getCSRFToken: () => 't',
    document: {
      getElementById: (id) => (id === 'photos-album-share-roles' ? { textContent: JSON.stringify(ROLES) } : null),
    },
    addEventListener() {},
    dispatchEvent: (event) => events.push(event),
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    AppAlert: { success: (m) => alerts.push(['success', m]), error: (m) => alerts.push(['error', m]) },
    navigator: { clipboard: { writeText: (text) => { copied.push(text); return Promise.resolve(); } } },
    wallClockToIso: (wall) => `${wall}Z`,
    URL,
    location: { origin: 'https://workspace.example' },
  });
  const m = ctx.albumShareModal();
  m.$refs = { dialog };
  return { m, requests, alerts, events, dialog, copied, routes: served };
}

async function opened(routes, options) {
  const parts = modal(routes, options);
  parts.m.openModal({ uuid: 'al1', title: 'Trip' });
  await new Promise((resolve) => setImmediate(resolve));
  return parts;
}

test('opening loads the album, its members, the groups and the links', async () => {
  const { m, dialog, requests } = await opened();

  assert.deepEqual(requests.map((r) => r[1]).sort(), [
    '/api/v1/groups', ALBUM_URL, `${ALBUM_URL}/links`, `${ALBUM_URL}/shares`,
  ]);
  assert.equal(dialog.open, true);
  assert.equal(m.albumTitle, 'Trip');
  // Who holds the album and whether it downloads are the album's own.
  assert.equal(m.owner.type, 'user');
  assert.equal(m.owner.username, 'owner');
  assert.equal(m.allowDownload(), true);
  assert.deepEqual(m.displayList().map((e) => [e.key, e.role, e.username]), [['user:2', 'contributor', 'bob']]);
  assert.equal(m.entrySubtitle(m.displayList()[0]), 'Bob B');
  assert.equal(m.hasChanges(), false);
});

test('a share with a group or a project is listed under what it names', async () => {
  const { m } = await opened({
    [`GET ${ALBUM_URL}/shares`]: [
      { uuid: 's-team', role: 'viewer', user: null, group: { id: 7, name: 'Team' }, project: null },
      { uuid: 's-web', role: 'manager', user: null, group: null, project: { uuid: 'p-1', name: 'Website' } },
    ],
  });

  assert.deepEqual(m.displayList().map((e) => [e.key, m.entryName(e), m.entrySubtitle(e), e.role]), [
    ['group:7', 'Team', 'Group', 'viewer'],
    ['project:p-1', 'Website', 'Project', 'manager'],
  ]);
});

test('an album that cannot be read lists nobody', async () => {
  const { m } = await opened({ [`GET ${ALBUM_URL}`]: null }, { failing: [`GET ${ALBUM_URL}`] });

  assert.equal(m.owner, null);
  assert.deepEqual(m.displayList(), []);
  assert.equal(m.loading, false);
  assert.equal(m.membersError, 'The members could not be loaded.');
});

test('a staged member joins the list as a viewer, and leaves it unsaved', async () => {
  const { m } = await opened();

  m.stageAdd({ type: 'user', id: 3, username: 'carol' });
  m.stageAdd({ type: 'user', id: 3, username: 'carol' });
  m.stageAdd({ type: 'user', id: 1, username: 'owner' });

  const added = m.displayList().filter((e) => e._pending);
  assert.deepEqual(added.map((e) => [e.key, e.role]), [['user:3', 'viewer']]);
  m.stageRemove('user:3');
  assert.equal(m.hasChanges(), false);
});

test('removing a member can be undone, and adding them back undoes it', async () => {
  const { m } = await opened();

  m.stageRemove('user:2');
  assert.equal(m.displayList()[0]._removed, true);
  m.stageAdd({ type: 'user', id: 2, username: 'bob' });
  assert.equal(m.displayList()[0]._removed, false);
  assert.equal(m.hasChanges(), false);
});

test('a role change back to the saved one is no change', async () => {
  const { m } = await opened();

  m.stageRoleChange('user:2', 'manager', false);
  assert.equal(m.displayList()[0].role, 'manager');
  m.stageRoleChange('user:2', 'contributor', false);
  assert.equal(m.hasChanges(), false);
});

test('the group picker leaves out the groups already members', async () => {
  const { m } = await opened();

  m.stageAdd({ type: 'group', id: 7, name: 'Team' });

  assert.deepEqual(m.selectableGroups().map((g) => g.name), ['Family']);
});

test('the group owning a group album is not offered', async () => {
  const { m } = await opened({
    [`GET ${ALBUM_URL}`]: { ...ALBUM, group: { id: 8, name: 'Family' } },
  });

  assert.deepEqual(m.selectableGroups().map((g) => g.name), ['Team']);
  assert.equal(m.entrySubtitle(m.owner), 'Group');
});

test('saving sends one request per change and announces it', async () => {
  const { m, requests, alerts, events, dialog } = await opened();
  m.stageAdd({ type: 'group', id: 7, name: 'Team' });
  m.stageRoleChange('group:7', 'contributor', true);
  m.stageAdd({ type: 'user', id: 3, username: 'carol' });
  m.stageRemove('user:3');
  m.stageRoleChange('user:2', 'manager', false);
  m.stageAllowDownload(false);
  requests.length = 0;

  await m.save();

  assert.deepEqual(requests.map((r) => [r[0], r[1], r[2]]), [
    ['POST', `${ALBUM_URL}/shares`, { group: 7, role: 'contributor' }],
    // A saved member changes role through their share.
    ['PATCH', `${SHARES_URL}/s-bob`, { role: 'manager' }],
    ['PATCH', ALBUM_URL, { allow_download: false }],
  ]);
  assert.deepEqual(alerts, [['success', 'Sharing updated']]);
  assert.equal(events[0].type, 'album-shares-changed');
  assert.equal(dialog.open, false);
});

test('a removal deletes the share, whatever it names', async () => {
  const { m, requests } = await opened({
    [`GET ${ALBUM_URL}/shares`]: [
      BOB_SHARE,
      { uuid: 's-web', role: 'viewer', user: null, group: null, project: { uuid: 'p-1', name: 'Website' } },
    ],
  });
  m.stageRemove('project:p-1');
  m.stageRemove('user:2');
  requests.length = 0;

  await m.save();

  assert.deepEqual(requests, [
    ['DELETE', `${SHARES_URL}/s-web`, undefined],
    ['DELETE', `${SHARES_URL}/s-bob`, undefined],
  ]);
});

test('a new member is named by what they are: a user, a group or a project', async () => {
  const { m, requests } = await opened();
  m.stageAdd({ type: 'user', id: 3, username: 'carol' });
  m.stageAdd({ type: 'project', id: 'p-1', name: 'Website' });
  requests.length = 0;

  await m.save();

  assert.deepEqual(requests, [
    ['POST', `${ALBUM_URL}/shares`, { user: 3, role: 'viewer' }],
    ['POST', `${ALBUM_URL}/shares`, { project: 'p-1', role: 'viewer' }],
  ]);
});

test('failed changes are counted', async () => {
  const { m, alerts } = await opened({}, { failing: [`POST ${ALBUM_URL}/shares`] });
  m.stageAdd({ type: 'user', id: 3, username: 'carol' });
  m.stageAdd({ type: 'user', id: 4, username: 'dave' });

  await m.save();

  assert.deepEqual(alerts, [['error', 'Some changes failed (2 errors)']]);
});

test('failed changes say why the first one was refused', async () => {
  const { m, alerts } = await opened(
    { [`POST ${ALBUM_URL}/shares`]: { non_field_errors: ['This album is already shared with them.'] } },
    { failing: [`POST ${ALBUM_URL}/shares`] },
  );
  m.stageAdd({ type: 'user', id: 3, username: 'carol' });

  await m.save();

  assert.deepEqual(alerts, [['error', 'Some changes failed (1 error) - This album is already shared with them.']]);
});

test('creating a link sends its settings and copies it', async () => {
  // The API gives the path of a link; the page hands out its whole address.
  const link = { uuid: 'l1', url: '/photos/shared/t', allow_download: true, view_count: 0 };
  const { m, requests, alerts, copied } = await opened({ [`POST ${ALBUM_URL}/links`]: link });
  m.showLinkForm = true;
  m.newLinkExpiry = '2030-01-31';
  m.newLinkPassword = 'secret';
  m.newLinkAllowDownload = true;

  await m.createLink();

  assert.deepEqual(requests.at(-1).slice(0, 3), [
    'POST',
    `${ALBUM_URL}/links`,
    { allow_download: true, expires_at: '2030-01-31T23:59:59Z', password: 'secret' },
  ]);
  assert.equal(m.links[0].uuid, 'l1');
  assert.equal(m.links[0].url, 'https://workspace.example/photos/shared/t');
  assert.equal(m.showLinkForm, false);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(copied, ['https://workspace.example/photos/shared/t']);
  assert.deepEqual(alerts, [['success', 'Link copied to clipboard']]);
});

test('a failed link creation says so', async () => {
  const { m, alerts } = await opened({}, { failing: [`POST ${ALBUM_URL}/links`] });

  await m.createLink();

  assert.deepEqual(alerts, [['error', 'Failed to create the link']]);
  assert.equal(m.creatingLink, false);
});

test('a link the server refuses says why, and keeps the form open', async () => {
  const { m, alerts } = await opened(
    { [`POST ${ALBUM_URL}/links`]: { expires_at: ['The expiry date must be in the future.'] } },
    { failing: [`POST ${ALBUM_URL}/links`] },
  );
  m.showLinkForm = true;

  await m.createLink();

  assert.deepEqual(alerts, [['error', 'The expiry date must be in the future.']]);
  assert.equal(m.showLinkForm, true);
  assert.equal(m.creatingLink, false);
});

test('a revocation the server refuses says why, and keeps the link', async () => {
  const { m, alerts } = await opened(
    {
      [`GET ${ALBUM_URL}/links`]: [{ uuid: 'l1', url: '/photos/shared/a' }],
      'DELETE /api/v1/photos/albums/links/l1': { detail: 'You do not have permission to perform this action.' },
    },
    { failing: ['DELETE /api/v1/photos/albums/links/l1'] },
  );

  await m.revokeLink('l1');

  assert.deepEqual(alerts, [['error', 'You do not have permission to perform this action.']]);
  assert.deepEqual(m.links.map((l) => l.uuid), ['l1']);
});

test('revoking a link drops it', async () => {
  const { m, requests } = await opened({
    [`GET ${ALBUM_URL}/links`]: [{ uuid: 'l1', url: '/photos/shared/a' }, { uuid: 'l2', url: '/photos/shared/b' }],
  });
  assert.deepEqual(m.links.map((l) => l.url), [
    'https://workspace.example/photos/shared/a', 'https://workspace.example/photos/shared/b',
  ]);

  await m.revokeLink('l1');

  // A link is revoked at its own address, not under its album.
  assert.deepEqual(requests.at(-1).slice(0, 2), ['DELETE', '/api/v1/photos/albums/links/l1']);
  assert.deepEqual(m.links.map((l) => l.uuid), ['l2']);
});

test('labels', () => {
  const { m } = modal();

  assert.equal(m.formatExpiry(null), 'Permanent');
  assert.match(m.formatExpiry('2030-01-31T12:00:00Z'), /^Until /);
  assert.equal(m.viewsLabel(1), '1 view');
  assert.equal(m.viewsLabel(0), '0 views');
  assert.equal(m.roleHint('viewer'), 'Browses the album');
  assert.equal(m.roleHint('nope'), '');
  assert.equal(m.entrySubtitle({ type: 'user', first_name: 'Bob', last_name: 'B' }), 'Bob B');
});

// --- One dialog, several albums ---

const settle = () => new Promise((resolve) => setImmediate(resolve));

const OTHER_URL = '/api/v1/photos/albums/al2';
const OTHER_ROUTES = {
  [`GET ${OTHER_URL}`]: { ...ALBUM, uuid: 'al2', title: 'Home', owner: { id: 5, username: 'eve' } },
  [`GET ${OTHER_URL}/shares`]: [],
  [`GET ${OTHER_URL}/links`]: [],
};

// Answers held back, by "METHOD url".
function holding(...keys) {
  const held = new Map();
  for (const key of keys) {
    const entry = {};
    entry.promise = new Promise((resolve) => { entry.release = resolve; });
    held.set(key, entry);
  }
  return held;
}

test('closing the dialog while it saves still sends every change to its album', async () => {
  const held = holding(`POST ${ALBUM_URL}/shares`);
  const { m, requests, alerts, events, dialog } = await opened(OTHER_ROUTES, { held });
  m.stageAdd({ type: 'user', id: 3, username: 'carol' });
  m.stageAdd({ type: 'user', id: 4, username: 'dave' });
  m.stageAllowDownload(false);
  requests.length = 0;

  const saved = m.save();
  m.closeModal();
  m.openModal({ uuid: 'al2', title: 'Home' });
  await settle();
  assert.equal(m.saving, false, 'the other album can be saved meanwhile');
  m.stageAdd({ type: 'group', id: 7, name: 'Team' });
  held.get(`POST ${ALBUM_URL}/shares`).release();
  await saved;

  assert.deepEqual(requests.filter((r) => r[0] !== 'GET'), [
    ['POST', `${ALBUM_URL}/shares`, { user: 3, role: 'viewer' }],
    ['POST', `${ALBUM_URL}/shares`, { user: 4, role: 'viewer' }],
    ['PATCH', ALBUM_URL, { allow_download: false }],
  ]);
  assert.deepEqual(alerts, [['success', 'Sharing updated']]);
  assert.deepEqual(events.at(-1).detail, { uuid: 'al1' });
  assert.equal(dialog.open, true);
  assert.equal(m.albumUuid, 'al2');
  assert.deepEqual(Array.from(m.pendingAdds).map((t) => t.name), ['Team']);
});

test('the late members and links of another album are dropped', async () => {
  const held = holding(`GET ${ALBUM_URL}/shares`, `GET ${ALBUM_URL}/links`);
  const { m } = await opened({
    ...OTHER_ROUTES,
    [`GET ${ALBUM_URL}`]: { ...ALBUM, allow_download: false },
    [`GET ${ALBUM_URL}/links`]: [{ uuid: 'l1', url: '/photos/shared/a' }],
  }, { held });
  m.closeModal();
  m.openModal({ uuid: 'al2', title: 'Home' });
  await settle();

  held.forEach((entry) => entry.release());
  await settle();

  assert.equal(m.owner.username, 'eve');
  assert.deepEqual(m.displayList(), []);
  assert.deepEqual(Array.from(m.links), []);
  assert.equal(m.allowDownload(), true);
});

test('a link created late is not listed under the album opened since', async () => {
  const held = holding(`POST ${ALBUM_URL}/links`);
  const { m, copied } = await opened({
    ...OTHER_ROUTES, [`POST ${ALBUM_URL}/links`]: { uuid: 'l1', url: '/photos/shared/a' },
  }, { held });

  const created = m.createLink();
  m.closeModal();
  m.openModal({ uuid: 'al2', title: 'Home' });
  await settle();
  m.showLinkForm = true;
  held.get(`POST ${ALBUM_URL}/links`).release();
  await created;

  assert.deepEqual(Array.from(m.links), []);
  assert.equal(m.showLinkForm, true);
  assert.equal(m.creatingLink, false);
  assert.deepEqual(copied, []);
});

test('members and links that could not be loaded say why, until the next album', async () => {
  const { m } = await opened(
    { ...OTHER_ROUTES, [`GET ${ALBUM_URL}/shares`]: { detail: 'Try again later.' } },
    { failing: [`GET ${ALBUM_URL}/shares`, `GET ${ALBUM_URL}/links`] },
  );
  assert.equal(m.membersError, 'Try again later.');
  assert.equal(m.linksError, 'The public links could not be loaded.');

  m.openModal({ uuid: 'al2', title: 'Home' });
  await settle();
  assert.deepEqual([m.membersError, m.linksError], ['', '']);
});

test('an album opened again lists the link created or revoked meanwhile', async () => {
  const link = { uuid: 'l1', url: '/photos/shared/a' };
  const REVOKE = 'DELETE /api/v1/photos/albums/links/l1';
  for (const [change, before, after] of [
    [`POST ${ALBUM_URL}/links`, [], [link]],
    [REVOKE, [link], []],
  ]) {
    const held = holding(change);
    const routes = { [`GET ${ALBUM_URL}/links`]: before, [`POST ${ALBUM_URL}/links`]: link };
    const { m, routes: served } = await opened(routes, { held });
    const done = change === REVOKE ? m.revokeLink('l1') : m.createLink();
    m.closeModal();
    // Opened again, with a list read before the change that answers after it.
    const late = holding(`GET ${ALBUM_URL}/links`).get(`GET ${ALBUM_URL}/links`);
    held.set(`GET ${ALBUM_URL}/links`, late);
    m.openModal({ uuid: 'al1', title: 'Trip' });
    await settle();
    held.delete(`GET ${ALBUM_URL}/links`);
    served[`GET ${ALBUM_URL}/links`] = after;
    held.get(change).release();
    await done;
    late.release();
    await settle();

    assert.deepEqual(m.links.map((l) => l.uuid), after.map((l) => l.uuid), change);
  }
});

test('an album opened again while its save runs takes no other change until it is over', async () => {
  const held = holding(`POST ${ALBUM_URL}/shares`);
  const { m, requests } = await opened({}, { held });
  m.stageAdd({ type: 'user', id: 3, username: 'carol' });
  m.stageRoleChange('user:2', 'manager', false);
  const saved = m.save();
  m.stageAdd({ type: 'user', id: 4, username: 'dave' });
  assert.equal(m.pendingAdds.length, 1, 'the save that is leaving would not hold it');
  m.closeModal();
  requests.length = 0;

  m.openModal({ uuid: 'al1', title: 'Trip' });
  await settle();
  m.stageAdd({ type: 'user', id: 4, username: 'dave' });
  assert.deepEqual([m.saving, m.loading, m.hasChanges()], [true, true, false]);
  assert.equal(requests.some((r) => r[1] === `${ALBUM_URL}/shares`), false);

  held.get(`POST ${ALBUM_URL}/shares`).release();
  await saved;
  assert.deepEqual([m.saving, m.loading], [false, false]);
  assert.deepEqual(requests.slice(-3).map((r) => r.slice(0, 2)), [
    ['PATCH', `${SHARES_URL}/s-bob`], ['GET', ALBUM_URL], ['GET', `${ALBUM_URL}/shares`],
  ]);
});

test('a link created or revoked while the links are read again stays as changed', async () => {
  const LIST = `GET ${ALBUM_URL}/links`;
  const old = { uuid: 'l1', url: '/photos/shared/a' };
  const link = { uuid: 'l2', url: '/photos/shared/b' };
  for (const [change, after] of [['createLink', [link, old]], ['revokeLink', []]]) {
    const held = new Map();
    const { m, routes } = await opened({ [LIST]: [old], [`POST ${ALBUM_URL}/links`]: link }, { held });
    const late = holding(LIST).get(LIST);
    held.set(LIST, late);
    const reload = m.loadLinks();
    held.delete(LIST);
    routes[LIST] = after;
    await m[change]('l1');
    late.release();
    await reload;

    assert.deepEqual(m.links.map((l) => l.uuid), after.map((l) => l.uuid), change);
  }
});

test('a link created under a list that failed to load reads it again', async () => {
  const LIST = `GET ${ALBUM_URL}/links`;
  const link = { uuid: 'l2', url: '/photos/shared/b' };
  const failing = [LIST];
  const { m, routes } = await opened({ [`POST ${ALBUM_URL}/links`]: link }, { failing });
  failing.length = 0;
  routes[LIST] = [link, { uuid: 'l1', url: '/photos/shared/a' }];

  await m.createLink();

  assert.equal(m.linksError, '');
  assert.deepEqual(m.links.map((l) => l.uuid), ['l2', 'l1']);
});
