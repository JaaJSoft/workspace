'use strict';

// Uploading from the Files page: the browser component decides name
// collisions, then hands the files to the upload queue. These tests drive
// the real queue over a fake XMLHttpRequest to pin what reaches the server.

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScripts } = require('../../../common/tests/js/loader');
const { listPage } = require('./api');

class FakeFormData {
  constructor() { this.fields = {}; }
  append(key, value) { this.fields[key] = value; }
}

function makePage({
  folder = 'folder-a', nameCollision = 'keep_both', existing = [], answers = [],
  search = '', inbox = {}, picked = null,
  fetch = async () => listPage(existing.map((name) => ({ name }))),
} = {}) {
  const dialogs = [];
  const pickers = [];
  const alerts = [];
  const history = [];
  const navigations = [];
  const removed = [];
  const sent = [];
  const state = { folder };
  const alpineInit = [];
  const stores = {};

  class FakeXhr {
    constructor() { this.upload = {}; this.status = 0; this.responseText = ''; }
    open(method, url) { this.method = method; this.url = url; }
    setRequestHeader() {}
    send(form) { this.form = form.fields; sent.push(this); }
    abort() { this.aborted = true; if (this.onabort) this.onabort(); }
    respond(status, body) {
      this.status = status;
      this.responseText = JSON.stringify(body);
      this.onload();
    }
  }

  const ctx = loadScripts(
    [
      'workspace/files/ui/static/files/ui/js/file_actions.js',
      'workspace/files/ui/static/files/ui/js/upload_queue.js',
      'workspace/files/ui/static/files/ui/js/browser.js',
    ],
    {
      tagsMixin: () => ({ toggleFileTag: async () => {} }),
      propertiesPanelMixin: () => ({}),
      document: {
        getElementById: (id) => {
          if (id === 'folder-browser') return { dataset: { folder: state.folder } };
          return null;
        },
        querySelector: () => null,
        addEventListener: (type, fn) => { if (type === 'alpine:init') alpineInit.push(fn); },
      },
      Alpine: {
        store: (name, value) => {
          if (value !== undefined) stores[name] = value;
          return stores[name];
        },
        effect: (fn) => fn(),
      },
      location: { pathname: '/files', search },
      getCSRFToken: () => 'token',
      getFilePrefs: () => ({ nameCollision }),
      URLSearchParams,
      fetch,
      AppDialog: {
        select: async (options) => { dialogs.push(options); return answers.shift(); },
        folderPicker: async (options) => { pickers.push(options); return picked; },
      },
      AppAlert: { error: (message) => alerts.push(message) },
      navHistory: { replace: (url) => history.push(url) },
      folderNav: { navigateTo: (url) => navigations.push(url) },
      incomingFiles: {
        get: async (id) => inbox[id] || null,
        remove: async (id) => { removed.push(id); },
      },
      addEventListener: () => {},
      dispatchEvent: () => true,
      CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
      XMLHttpRequest: FakeXhr,
      FormData: FakeFormData,
      setTimeout: () => 0,
      clearTimeout: () => {},
    },
  );
  alpineInit.forEach((fn) => fn());
  const browser = ctx.fileBrowser();
  return { browser, sent, state, dialogs, pickers, alerts, history, navigations, removed };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

function fakeFile(name, size = 100) {
  return { name, size };
}

test('files dropped in a folder still land there after the user navigates away', async () => {
  const { browser, sent, state } = makePage({ folder: 'folder-a' });

  browser.uploadFiles(['one.jpg', 'two.jpg', 'three.jpg', 'four.jpg'].map((name) => fakeFile(name)));
  await settle();
  assert.equal(sent.length, 3, 'the fourth file waits for a free slot');

  state.folder = 'folder-b';
  sent[0].respond(201, { uuid: 'u1', name: 'one.jpg' });
  await settle();

  assert.equal(sent.length, 4);
  assert.deepEqual(
    sent.map((xhr) => xhr.form.parent),
    ['folder-a', 'folder-a', 'folder-a', 'folder-a'],
  );
});

test('the bytes of a file go up in the file field', async () => {
  const { browser, sent } = makePage({ folder: 'folder-a' });
  const upload = fakeFile('one.jpg');

  browser.uploadFiles([upload]);
  await settle();

  assert.deepEqual({ ...sent[0].form }, { name: 'one.jpg', node_type: 'file', file: upload, parent: 'folder-a', on_conflict: 'rename' });
  assert.equal(`${sent[0].method} ${sent[0].url}`, 'POST /api/v1/files');
});

test('the names of a folder are read to its last page before a collision is decided', async () => {
  const urls = [];
  const first = Array.from({ length: 1000 }, (_, i) => ({ name: `photo-${i}.jpg` }));
  const pages = [listPage(first, true), listPage([{ name: 'Late.JPG' }], false)];
  const { browser, dialogs } = makePage({
    folder: 'folder-a',
    nameCollision: 'ask',
    answers: ['skip'],
    fetch: async (url) => { urls.push(url); return pages.shift(); },
  });

  await browser.uploadFiles([fakeFile('late.jpg')]);

  assert.deepEqual(urls, [
    '/api/v1/files?node_type=file&parent=folder-a&limit=1000&offset=0',
    '/api/v1/files?node_type=file&parent=folder-a&limit=1000&offset=1000',
  ]);
  assert.equal(dialogs.length, 1, 'a name on the second page still collides');
});

test('the personal root is listed as the roots of the personal tree', async () => {
  const urls = [];
  const { browser } = makePage({
    folder: '',
    nameCollision: 'skip',
    fetch: async (url) => { urls.push(url); return listPage([]); },
  });

  await browser.uploadFiles([fakeFile('a.jpg')]);

  assert.deepEqual(urls, ['/api/v1/files?node_type=file&parent=none&scope=mine&limit=1000&offset=0']);
});

test('a folder that cannot be listed is taken as empty', async () => {
  const { browser, sent, dialogs } = makePage({
    nameCollision: 'ask',
    fetch: async () => ({ ok: false, status: 503 }),
  });

  await browser.uploadFiles([fakeFile('a.jpg')]);
  await settle();

  assert.equal(dialogs.length, 0);
  assert.equal(sent.length, 1);
});

test('a conflict answer can be applied to the remaining conflicts of the batch', async () => {
  const { browser, sent, dialogs } = makePage({
    nameCollision: 'ask',
    existing: ['a.jpg', 'b.jpg', 'c.jpg'],
    answers: [{ value: 'replace', checked: true }],
  });

  await browser.uploadFiles([fakeFile('a.jpg'), fakeFile('new.jpg'), fakeFile('b.jpg'), fakeFile('c.jpg')]);

  assert.equal(dialogs.length, 1, 'asked once for the whole batch');
  assert.equal(dialogs[0].checkbox, 'Do the same for the 2 other conflicts');
  for (const xhr of sent) {
    xhr.respond(201, { uuid: xhr.form.name, name: xhr.form.name });
    await settle();
  }
  assert.deepEqual(
    sent.map((xhr) => `${xhr.form.name}:${xhr.form.on_conflict || ''}`),
    ['a.jpg:replace', 'new.jpg:', 'b.jpg:replace', 'c.jpg:replace'],
  );
});

test('without the checkbox each conflict is asked on its own, the last without the option', async () => {
  const { browser, dialogs } = makePage({
    nameCollision: 'ask',
    existing: ['a.jpg', 'b.jpg'],
    answers: [{ value: 'skip', checked: false }, 'rename'],
  });

  await browser.uploadFiles([fakeFile('a.jpg'), fakeFile('b.jpg')]);

  assert.equal(dialogs.length, 2);
  assert.equal(dialogs[1].checkbox, '');
});

test('incoming files go up to the folder picked for them', async () => {
  const { browser, sent, pickers, history, navigations, removed } = makePage({
    folder: '',
    search: '?incoming=share-1',
    inbox: { 'share-1': [fakeFile('a.jpg'), fakeFile('b.pdf')] },
    picked: { uuid: 'folder-b', name: 'B' },
  });

  await browser.receiveIncomingFiles();
  await settle();

  assert.equal(pickers.length, 1);
  assert.equal(pickers[0].message, 'Choose the folder to save the 2 shared files in.');
  assert.deepEqual(navigations, ['/files/folder-b']);
  assert.deepEqual(sent.map((xhr) => `${xhr.form.name}:${xhr.form.parent}`), ['a.jpg:folder-b', 'b.pdf:folder-b']);
  assert.deepEqual(removed, ['share-1']);
  assert.deepEqual(history, ['/files']);
});

test('incoming files picked for the personal root go up without a parent', async () => {
  const { browser, sent, navigations } = makePage({
    folder: 'folder-a',
    search: '?incoming=share-1',
    inbox: { 'share-1': [fakeFile('a.jpg')] },
    picked: { uuid: null, name: 'My files' },
  });

  await browser.receiveIncomingFiles();
  await settle();

  assert.deepEqual(navigations, ['/files']);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].form.parent, undefined);
});

test('closing the picker drops the incoming files without uploading them', async () => {
  const { browser, sent, removed, history } = makePage({
    search: '?incoming=share-1',
    inbox: { 'share-1': [fakeFile('a.jpg')] },
    picked: null,
  });

  await browser.receiveIncomingFiles();
  await settle();

  assert.equal(sent.length, 0);
  assert.deepEqual(removed, ['share-1']);
  assert.deepEqual(history, ['/files']);
});

test('a share the inbox does not hold is reported instead of opening the picker', async () => {
  for (const search of ['?incoming=gone', '?incoming=']) {
    const { browser, pickers, alerts, history } = makePage({ search });

    await browser.receiveIncomingFiles();

    assert.equal(pickers.length, 0);
    assert.deepEqual(alerts, ['The shared files could not be received. Share them again.']);
    assert.deepEqual(history, ['/files']);
  }
});

test('a page opened without incoming files does nothing', async () => {
  const { browser, pickers, alerts, history } = makePage({ search: '?tag=x' });

  await browser.receiveIncomingFiles();

  assert.equal(pickers.length + alerts.length + history.length, 0);
});

test('an uploaded folder recreates its subfolders and reuses one that exists', async () => {
  const created = [];
  const listed = [];
  // folder-a already holds a "Trip" folder; everything below it is new.
  const existingFolders = { 'folder-a': [{ name: 'trip', uuid: 'trip-uuid' }] };
  const fetch = async (url, options = {}) => {
    if (options.method === 'POST') {
      const body = JSON.parse(options.body);
      created.push(`${body.parent}/${body.name}`);
      return { ok: true, json: async () => ({ uuid: `${body.name}-uuid` }) };
    }
    const params = new URL(url, 'http://x').searchParams;
    if (params.get('node_type') === 'folder') {
      listed.push(params.get('parent'));
      return listPage(existingFolders[params.get('parent')] || []);
    }
    return listPage([]);
  };
  const { browser, sent } = makePage({ folder: 'folder-a', fetch });
  browser.refreshFolderBrowser = () => {};
  const picked = (path) => ({ name: path.split('/').pop(), size: 1, webkitRelativePath: path });

  await browser.handleUpload({
    target: {
      files: [picked('Trip/a.jpg'), picked('Trip/day1/b.jpg'), picked('Trip/day1/raw/c.jpg')],
      value: 'x',
    },
  });
  await settle();

  assert.deepEqual(created, ['trip-uuid/day1', 'day1-uuid/raw']);
  assert.deepEqual(
    sent.map((xhr) => `${xhr.form.parent}/${xhr.form.name}`),
    ['trip-uuid/a.jpg', 'day1-uuid/b.jpg', 'raw-uuid/c.jpg'],
  );
});

// A FileSystemEntry tree as a drop hands it over: { name: children } for a
// folder, a name for a file. A folder's reader gives its children two at a
// time, then an empty batch.
function droppedEntry(name, children) {
  if (children === undefined) {
    return { isFile: true, isDirectory: false, name, file: (resolve) => resolve({ name, size: 1 }) };
  }
  const kids = Object.entries(children).map(([child, sub]) => droppedEntry(child, sub));
  return {
    isFile: false,
    isDirectory: true,
    name,
    createReader() {
      let given = 0;
      return {
        readEntries(resolve) {
          resolve(kids.slice(given, given + 2));
          given += 2;
        },
      };
    },
  };
}

function dropOf(entries) {
  return {
    preventDefault() {},
    dataTransfer: {
      items: entries.map((entry) => ({ kind: 'file', webkitGetAsEntry: () => entry })),
      files: entries.filter((entry) => entry.isFile).map((entry) => ({ name: entry.name, size: 1 })),
    },
  };
}

test('a folder dropped from the system goes up whole, with its subfolders', async () => {
  const created = [];
  const fetch = async (url, options = {}) => {
    if (options.method === 'POST') {
      const body = JSON.parse(options.body);
      created.push(`${body.parent}/${body.name}`);
      return { ok: true, json: async () => ({ uuid: `${body.name}-uuid` }) };
    }
    return listPage([]);
  };
  const { browser, sent } = makePage({ folder: 'folder-a', fetch });
  Object.defineProperty(browser, 'canUpload', { get: () => true });
  browser.refreshFolderBrowser = () => {};

  await browser.onFileDrop(dropOf([
    droppedEntry('Trip', { 'a.jpg': undefined, 'b.jpg': undefined, 'c.jpg': undefined, day1: { 'd.jpg': undefined } }),
    droppedEntry('loose.txt'),
  ]));
  // The queue sends three at a time: each answer lets the next one go.
  for (let i = 0; i < sent.length; i += 1) {
    sent[i].respond(201, { uuid: `u${i}`, name: sent[i].form.name });
    await settle();
  }

  assert.deepEqual(created, ['folder-a/Trip', 'Trip-uuid/day1']);
  assert.deepEqual(
    sent.map((xhr) => `${xhr.form.parent}/${xhr.form.name}`).sort(),
    ['Trip-uuid/a.jpg', 'Trip-uuid/b.jpg', 'Trip-uuid/c.jpg', 'day1-uuid/d.jpg', 'folder-a/loose.txt'].sort(),
  );
});

test('dropped files without a folder go up as before', async () => {
  const { browser, sent } = makePage({ folder: 'folder-a' });
  Object.defineProperty(browser, 'canUpload', { get: () => true });

  await browser.onFileDrop(dropOf([droppedEntry('one.txt'), droppedEntry('two.txt')]));
  await settle();

  assert.deepEqual(sent.map((xhr) => `${xhr.form.parent}/${xhr.form.name}`), ['folder-a/one.txt', 'folder-a/two.txt']);
});

test('an empty folder dropped from the system is created, and so is an empty subfolder', async () => {
  const created = [];
  const fetch = async (url, options = {}) => {
    if (options.method === 'POST') {
      const body = JSON.parse(options.body);
      created.push(`${body.parent}/${body.name}`);
      return { ok: true, json: async () => ({ uuid: `${body.name}-uuid` }) };
    }
    return listPage([]);
  };
  const { browser, sent } = makePage({ folder: 'folder-a', fetch });
  Object.defineProperty(browser, 'canUpload', { get: () => true });
  browser.refreshFolderBrowser = () => {};

  await browser.onFileDrop(dropOf([droppedEntry('Empty', {}), droppedEntry('Trip', { 'a.jpg': undefined, later: {} })]));
  sent.forEach((xhr, i) => xhr.respond(201, { uuid: `u${i}`, name: xhr.form.name }));
  await settle();

  assert.deepEqual(created, ['folder-a/Empty', 'folder-a/Trip', 'Trip-uuid/later']);
  assert.deepEqual(sent.map((xhr) => `${xhr.form.parent}/${xhr.form.name}`), ['Trip-uuid/a.jpg']);
});

test('a dropped folder lands where it was dropped, even if the user moves on while it is read', async () => {
  const created = [];
  const fetch = async (url, options = {}) => {
    if (options.method === 'POST') {
      const body = JSON.parse(options.body);
      created.push(`${body.parent}/${body.name}`);
      return { ok: true, json: async () => ({ uuid: `${body.name}-uuid` }) };
    }
    return listPage([]);
  };
  const { browser, sent, state } = makePage({ folder: 'folder-a', fetch });
  Object.defineProperty(browser, 'canUpload', { get: () => true });
  browser.refreshFolderBrowser = () => {};
  const trip = droppedEntry('Trip', { 'a.jpg': undefined });
  const createReader = trip.createReader;
  trip.createReader = () => {
    state.folder = 'folder-b';
    return createReader();
  };

  await browser.onFileDrop(dropOf([trip]));
  await settle();

  assert.deepEqual(created, ['folder-a/Trip']);
  assert.deepEqual(sent.map((xhr) => `${xhr.form.parent}/${xhr.form.name}`), ['Trip-uuid/a.jpg']);
});

test('folders created before one that fails show in the listing', async () => {
  const created = [];
  const fetch = async (url, options = {}) => {
    if (options.method === 'POST') {
      const body = JSON.parse(options.body);
      if (body.name === 'Second') return { ok: false, status: 500, json: async () => ({}) };
      created.push(body.name);
      return { ok: true, json: async () => ({ uuid: `${body.name}-uuid` }) };
    }
    return listPage([]);
  };
  const { browser, alerts } = makePage({ folder: 'folder-a', fetch });
  Object.defineProperty(browser, 'canUpload', { get: () => true });
  let refreshes = 0;
  browser.refreshFolderBrowser = () => { refreshes += 1; };

  await browser.onFileDrop(dropOf([droppedEntry('First', {}), droppedEntry('Second', {})]));
  await settle();

  assert.deepEqual(created, ['First']);
  assert.equal(alerts.length, 1);
  assert.equal(refreshes, 1);
});
