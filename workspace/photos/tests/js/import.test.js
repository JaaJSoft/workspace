const test = require('node:test');
const assert = require('node:assert/strict');
const { loadScript, loadScripts } = require('../../../common/tests/js/loader');

// What base.html loads on every page, ahead of import.js.
const API_ERRORS = ['workspace/common/static/ui/js/uuid.js', 'workspace/common/static/ui/js/api_errors.js'];
const IMPORT_JS = 'workspace/photos/ui/static/photos/ui/js/import.js';

// The import folder as the API answers it and as the page embeds it.
const importFolder = (uuid, path, { group = null, davPath = null } = {}) => ({
  folder: { uuid, name: path.split('/').pop() },
  name: path.split('/').pop(),
  path,
  group,
  dav_path: davPath,
});

function load({
  folder = null, fetchResponse = null, sortOk = () => true, ensureOk = true, saveOk = true, picked = null,
} = {}) {
  const added = [];
  const warnings = [];
  const errors = [];
  const requests = [];
  // The upload queue store: rows as createUploadQueue keeps them.
  const uploads = {
    items: [],
    add(entries) {
      added.push(...entries);
      for (const entry of entries) {
        uploads.items.push({ id: uploads.items.length + 1, folderId: entry.folderId, status: 'queued', uuid: null });
      }
    },
  };
  const ctx = loadScripts([...API_ERRORS, IMPORT_JS], {
    document: {
      getElementById: (id) => ({
        'photos-import-folder-data': { textContent: JSON.stringify(folder) },
        'photos-library-extensions-data': {
          textContent: JSON.stringify(['cr3', 'dng', 'heic', 'jpg', 'mov', 'nef']),
        },
      })[id] || null,
    },
    location: { origin: 'https://cloud.example.org' },
    getCSRFToken: () => 'token',
    fetch: async (url, options) => {
      requests.push({ url, method: options.method, body: options.body });
      let ok = true;
      if (url.endsWith('/sort')) ok = sortOk();
      if (url.endsWith('/ensure')) ok = ensureOk;
      if (options.method === 'PUT') ok = saveOk;
      return { ok, json: async () => fetchResponse };
    },
    Alpine: { store: () => uploads },
    AppAlert: { warning: (message) => warnings.push(message), error: (message) => errors.push(message) },
    AppDialog: { folderPicker: async () => picked },
  });
  return { ctx, mixin: ctx.photosImportMixin(), added, warnings, errors, requests, uploads };
}

const file = (name, type) => ({ name, type });

test('only photos and videos are importable', () => {
  const { ctx } = load();

  assert.equal(ctx.photosImportable(file('a.jpg', 'image/jpeg')), true);
  assert.equal(ctx.photosImportable(file('a.mov', 'video/quicktime')), true);
  assert.equal(ctx.photosImportable(file('IMG_0001.HEIC', '')), true);
  assert.equal(ctx.photosImportable(file('DSC_0059.NEF', '')), true);
  assert.equal(ctx.photosImportable(file('IMG_1361.dng', '')), true);
  assert.equal(ctx.photosImportable(file('_MG_2587.CR3', '')), true);
  assert.equal(ctx.photosImportable(file('logo.svg', 'image/svg+xml')), false);
  assert.equal(ctx.photosImportable(file('notes.pdf', 'application/pdf')), false);
  assert.equal(ctx.photosImportable(file('archive', '')), false);
});

test('an import queues the media into the resolved folder, keeping both on a name clash', async () => {
  const { mixin, added, warnings, requests } = load({ fetchResponse: importFolder('f1', 'Photos') });

  await mixin.importFiles([file('a.jpg', 'image/jpeg'), file('b.txt', 'text/plain')]);

  // Asked for per import: the default folder is created by the first one.
  assert.deepEqual(requests.map(({ url, method }) => ({ url, method })), [
    { url: '/api/v1/photos/import-folder/ensure', method: 'POST' },
  ]);
  assert.equal(added.length, 1);
  assert.equal(added[0].file.name, 'a.jpg');
  assert.equal(added[0].folderId, 'f1');
  assert.equal(added[0].onConflict, 'rename');
  assert.equal(warnings.length, 1);
  assert.equal(mixin.importFolder.folder.uuid, 'f1');
});

test('an import folder the server cannot open queues nothing, and says why', async () => {
  const { mixin, added, errors } = load({ ensureOk: false, fetchResponse: { detail: 'Your storage is full.' } });

  await mixin.importFiles([file('a.jpg', 'image/jpeg')]);

  assert.equal(added.length, 0);
  assert.deepEqual(errors, ['Your storage is full.']);
});

test('an import folder refused without a reason says it could not be opened', async () => {
  const { mixin, errors } = load({ ensureOk: false, fetchResponse: null });

  await mixin.importFiles([file('a.jpg', 'image/jpeg')]);

  assert.deepEqual(errors, ['Could not open the import folder']);
});

test('nothing importable never creates the folder', async () => {
  const { mixin, added, requests } = load();

  await mixin.importFiles([file('b.txt', 'text/plain')]);

  assert.equal(requests.length, 0);
  assert.equal(added.length, 0);
});

test('the WebDAV address is the path the server gives for the import folder, encoded', () => {
  const personal = load({
    folder: importFolder('f', 'Camera Roll/2024', { davPath: '/My Files/Camera Roll/2024' }),
  });
  const shared = load({
    folder: importFolder('g', 'Holidays', { group: { id: 4, name: 'Family' } }),
  });

  assert.equal(
    personal.mixin.importDavUrl(),
    'https://cloud.example.org/dav/My%20Files/Camera%20Roll/2024/',
  );
  assert.equal(personal.mixin.importFolderLabel(), 'Camera Roll/2024');
  assert.equal(shared.mixin.importDavUrl(), '');
  assert.equal(shared.mixin.importFolderLabel(), 'Holidays (Family)');
});

test('choosing an import folder names it by uuid, and shows what the server answers', async () => {
  const { mixin, requests, errors } = load({
    picked: { uuid: 'f2' },
    fetchResponse: importFolder('f2', 'Trips/2024'),
  });

  await mixin.chooseImportFolder();

  assert.deepEqual(requests, [
    { url: '/api/v1/photos/import-folder', method: 'PUT', body: JSON.stringify({ folder: 'f2' }) },
  ]);
  assert.equal(mixin.importFolderLabel(), 'Trips/2024');
  assert.deepEqual(errors, []);
});

test('a folder the server refuses leaves the import folder as it was, and says why', async () => {
  const { mixin, errors } = load({
    folder: importFolder('f1', 'Photos'),
    picked: { uuid: 'f2' },
    saveOk: false,
    fetchResponse: { folder: ['This item does not exist or is out of your reach.'] },
  });

  await mixin.chooseImportFolder();

  assert.deepEqual(errors, ['This item does not exist or is out of your reach.']);
  assert.equal(mixin.importFolder.folder.uuid, 'f1');
});

// ── Sorting by date ──────────────────────────────────────

const SORT_API = '/api/v1/photos/import-folder/sort';

async function importedTwo({ sortByDate, sortOk }) {
  const loaded = load({ fetchResponse: importFolder('f1', 'Pictures'), sortOk });
  loaded.mixin.photoPrefs = { import_by_date: sortByDate };
  // Something another page queued, into another folder.
  loaded.uploads.items.push({ id: 99, folderId: 'other', status: 'done', uuid: 'elsewhere' });
  await loaded.mixin.importFiles([file('a.jpg', 'image/jpeg'), file('b.jpg', 'image/jpeg')]);
  loaded.requests.length = 0;
  return loaded;
}

test('a finished import is reported for sorting, once, and only its own rows', async () => {
  const { mixin, uploads, requests } = await importedTwo({ sortByDate: true });
  const [, a, b] = uploads.items;
  a.status = 'done';
  a.uuid = 'u-a';
  b.status = 'cancelled';

  await mixin._sortImportsByDate();
  await mixin._sortImportsByDate();

  assert.deepEqual(requests, [
    { url: SORT_API, method: 'POST', body: JSON.stringify({ uuids: ['u-a'] }) },
  ]);
});

test('a failed row waits for its retry before it is reported', async () => {
  const { mixin, uploads, requests } = await importedTwo({ sortByDate: true });
  const [, a, b] = uploads.items;
  a.status = 'done';
  a.uuid = 'u-a';
  b.status = 'failed';
  await mixin._sortImportsByDate();

  b.status = 'done';
  b.uuid = 'u-b';
  await mixin._sortImportsByDate();

  assert.deepEqual(
    requests.map((request) => JSON.parse(request.body).uuids),
    [['u-a'], ['u-b']],
  );
});

test('with the preference off nothing is reported, not even later', async () => {
  const { mixin, uploads, requests } = await importedTwo({ sortByDate: false });
  for (const row of uploads.items.slice(1)) {
    row.status = 'done';
    row.uuid = `u-${row.id}`;
  }
  mixin._sortImportsByDate();
  mixin.photoPrefs.import_by_date = true;
  mixin._sortImportsByDate();

  assert.equal(requests.length, 0);
});

test('a report the server refused goes again with the next one', async () => {
  const answers = [false, true];
  const { mixin, uploads, requests } = await importedTwo({ sortByDate: true, sortOk: () => answers.shift() });
  for (const row of uploads.items.slice(1)) {
    row.status = 'done';
    row.uuid = `u-${row.id}`;
  }

  await mixin._sortImportsByDate();
  await mixin._sortImportsByDate();
  await mixin._sortImportsByDate();

  assert.deepEqual(
    requests.map((request) => JSON.parse(request.body).uuids),
    [['u-2', 'u-3'], ['u-2', 'u-3']],
  );
});

test('a report on its way is not sent twice', async () => {
  const { mixin, uploads, requests } = await importedTwo({ sortByDate: true });
  const [, a] = uploads.items;
  a.status = 'done';
  a.uuid = 'u-a';

  const first = mixin._sortImportsByDate();
  const second = mixin._sortImportsByDate();
  await Promise.all([first, second]);

  assert.equal(requests.length, 1);
});

test('after an import, the poll fetches the analysis badge alone until nothing is pending', async () => {
  let pending = 3;
  const timers = [];
  const refreshes = [];
  const swaps = [];
  const ctx = loadScript(IMPORT_JS, {
    document: {
      getElementById: () => null,
      querySelector: (selector) => (selector === '[data-photos-pending]' && pending > 0 ? {} : null),
    },
    location: { href: 'https://cloud.example.org/photos?scope=all', search: '?scope=all' },
    setTimeout: (fn) => timers.push(fn),
    clearTimeout: () => {},
    URL,
  });
  const mixin = ctx.photosImportMixin();
  mixin._refresh = async (targets) => refreshes.push(Array.from(targets));
  mixin.$ajax = async (url, options) => {
    swaps.push({ url, target: options.target });
    pending -= 1;
  };

  await mixin._showImported();
  while (timers.length) await timers.shift()();

  assert.deepEqual(refreshes, [
    ['photos-nav', 'photos-content'],
    ['photos-nav', 'photos-content'],
  ]);
  assert.deepEqual(swaps, [
    { url: '/photos/pending?scope=all', target: 'photos-pending' },
    { url: '/photos/pending?scope=all', target: 'photos-pending' },
    { url: '/photos/pending?scope=all', target: 'photos-pending' },
  ]);
});

test('the poll outlives the viewer, the properties panel and a map moved, not a navigation', async () => {
  for (const [address, followed] of [
    ['https://cloud.example.org/photos?scope=all&open=u1', true],
    ['https://cloud.example.org/photos?scope=all&open=u1&properties=u1', true],
    ['https://cloud.example.org/photos?scope=all&lat=1&lng=2&z=3&from=2024-01&to=2024-02', true],
    ['https://cloud.example.org/photos?scope=mine', false],
    ['https://cloud.example.org/photos/albums/al1?scope=all', false],
  ]) {
    const timers = [];
    const swaps = [];
    const location = { href: 'https://cloud.example.org/photos?scope=all', search: '' };
    const ctx = loadScript(IMPORT_JS, {
      document: { getElementById: () => null, querySelector: () => ({}) },
      location,
      setTimeout: (fn) => timers.push(fn),
      clearTimeout: () => {},
      URL,
    });
    const mixin = ctx.photosImportMixin();
    mixin._refresh = async () => {};
    mixin.$ajax = async (url) => swaps.push(url);
    await mixin._showImported();

    location.href = address;
    await timers.shift()();

    assert.equal(swaps.length, followed ? 1 : 0, address);
    assert.equal(timers.length, followed ? 1 : 0, address);
  }
});
