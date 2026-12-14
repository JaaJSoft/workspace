// Task references in the markdown editor (task_reference_links.js): what reads
// as a reference, how the reader's tasks are asked for, and which ones the
// editor draws as links. An ES module, so it is imported rather than run
// through the classic-script loader.
const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const MODULE = pathToFileURL(
  path.join(__dirname, '..', '..', 'ui', 'static', 'projects', 'ui', 'js', 'task_reference_links.js')
).href;

let refs;
test.before(async () => {
  refs = await import(MODULE);
});

const task = (reference, extra = {}) => ({
  reference,
  uuid: 'uuid-' + reference,
  url: '/projects/p?task=uuid-' + reference,
  title: 'Task ' + reference,
  ...extra,
});

function respond(tasks, { ok = true } = {}) {
  return Promise.resolve({ ok, json: () => Promise.resolve(tasks) });
}

test('referencesInText finds the references of running text', () => {
  assert.deepStrictEqual(
    refs.referencesInText('Blocked by WR-42, see AB2-7.').map((hit) => hit.reference),
    ['WR-42', 'AB2-7'],
  );
});

test('referencesInText gives the offsets of the reference as written', () => {
  const [hit] = refs.referencesInText('see WR-042');
  assert.deepStrictEqual({ ...hit }, { reference: 'WR-42', from: 4, to: 10 });
});

test('referencesInText leaves out what only looks like a reference', () => {
  for (const text of [
    'covid-19 utf-8',
    '/docs/WR-42',
    '#WR-42',
    '@WR-42',
    'WR-42.txt',
    'WR-42x',
    'éWR-42',
    'X-1',
  ]) {
    assert.deepStrictEqual(refs.referencesInText(text), [], text);
  }
});

test('the resolver asks for each reference once, keys in any case folded', async () => {
  const urls = [];
  const resolver = refs.createReferenceResolver('/api/v1/projects/tasks', (url) => {
    urls.push(url);
    return respond([task('WR-42')]);
  });
  await resolver.resolve(['WR-42', 'WR-7', 'WR-42']);
  await resolver.resolve(['WR-42', 'WR-7']);
  assert.equal(urls.length, 1);
  const params = new URL(urls[0], 'http://x').searchParams;
  assert.equal(params.get('reference'), 'WR-42,WR-7');
  assert.equal(params.get('include_archived'), 'true');
  assert.equal(resolver.known.get('WR-42').uuid, 'uuid-WR-42');
  // Asked and not reachable: known, as nothing.
  assert.equal(resolver.known.get('WR-7'), null);
});

test('the resolver asks in batches that keep the address short', async () => {
  const batches = [];
  const resolver = refs.createReferenceResolver('/t', (url) => {
    batches.push(new URL(url, 'http://x').searchParams.get('reference').split(','));
    return respond([]);
  });
  await resolver.resolve(Array.from({ length: 250 }, (_, i) => 'WR-' + (i + 1)));
  assert.deepStrictEqual(batches.map((batch) => batch.length), [100, 100, 50]);
});

test('a failed request leaves its references to be asked again', async () => {
  let calls = 0;
  const resolver = refs.createReferenceResolver('/t', () => {
    calls += 1;
    return calls === 1 ? respond([], { ok: false }) : respond([task('WR-1')]);
  });
  await resolver.resolve(['WR-1']);
  assert.equal(resolver.known.has('WR-1'), false);
  await resolver.resolve(['WR-1']);
  assert.equal(resolver.known.get('WR-1').reference, 'WR-1');
});

// A ProseMirror document as far as the module reads it: textblocks at the top
// level, each holding text nodes and inline leaves (a hard break, an image).
function text(value, marks = []) {
  return { isText: true, text: value, nodeSize: value.length, type: { spec: {} }, marks };
}
function leaf() {
  return { isText: false, nodeSize: 1, type: { spec: {} }, marks: [] };
}
function block(children, spec = {}) {
  const size = children.reduce((total, child) => total + child.nodeSize, 0);
  return {
    isText: false,
    isTextblock: true,
    nodeSize: size + 2,
    type: { spec },
    forEach(callback) {
      let offset = 0;
      for (const child of children) {
        callback(child, offset);
        offset += child.nodeSize;
      }
    },
  };
}
function doc(...blocks) {
  return {
    descendants(callback) {
      let pos = 0;
      for (const node of blocks) {
        callback(node, pos);
        pos += node.nodeSize;
      }
    },
  };
}
const codeMark = { type: { name: 'inlineCode', spec: { code: true } } };
const linkMark = { type: { name: 'link', spec: {} } };

test('referencesInDoc skips code blocks, code spans and existing links', () => {
  const found = refs.referencesInDoc(
    doc(
      block([text('see WR-1 and '), text('WR-2', [codeMark]), text(' WR-3', [linkMark])]),
      block([text('WR-4')], { code: true }),
      block([text('WR-5')]),
    ),
  );
  assert.deepStrictEqual(
    found.map((hit) => [hit.reference, hit.from, hit.to]),
    [['WR-1', 5, 9], ['WR-5', 31, 35]],
  );
});

test('the editor links only the references the reader can open', async () => {
  let spec;
  const resolver = refs.createReferenceResolver('/t', () => respond([task('WR-1')]));
  await resolver.resolve(['WR-1', 'WR-2']);
  refs.createTaskReferenceLinks({
    $prose: (build) => build(),
    Plugin: class {
      constructor(pluginSpec) {
        spec = pluginSpec;
      }
    },
    Decoration: { inline: (from, to, attrs) => ({ from, to, attrs }) },
    DecorationSet: { create: (_, decorations) => decorations },
    resolver,
  });
  const decorations = spec.state.init(null, { doc: doc(block([text('WR-1 and WR-2')])) });
  assert.deepStrictEqual(
    decorations.map((d) => [d.from, d.to, d.attrs.nodeName, d.attrs.href, d.attrs.class]),
    [[1, 5, 'a', '/projects/p?task=uuid-WR-1', 'task-reference']],
  );
});

const boldMark = { type: { name: 'strong', spec: {} } };
const hits = (found) => found.map((hit) => [hit.reference, hit.from, hit.to]);

test('referencesInDoc reads a word across formatting marks', () => {
  assert.deepStrictEqual(
    hits(refs.referencesInDoc(doc(block([text('WR-42'), text('x', [boldMark])])))),
    [],
  );
  assert.deepStrictEqual(
    hits(refs.referencesInDoc(doc(block([text('WR-42', [boldMark]), text(', done')])))),
    [['WR-42', 1, 6]],
  );
});

test('referencesInDoc ends a word at an inline leaf', () => {
  assert.deepStrictEqual(
    hits(refs.referencesInDoc(doc(block([text('WR-42'), leaf(), text('x')])))),
    [['WR-42', 1, 6]],
  );
});

test('referencesInDoc leaves typed-out addresses and paths alone', () => {
  assert.deepStrictEqual(
    hits(refs.referencesInDoc(doc(block([text('https://x.test/?t=WR-1 WR-2/docs WR-3')])))),
    [['WR-3', 34, 38]],
  );
});

test('referencesInDoc recognises an address in any case', () => {
  assert.deepStrictEqual(
    hits(refs.referencesInDoc(doc(block([text('HTTPS://x.test/?t=WR-1 WWW.x.test/WR-2')])))),
    [],
  );
});

test('referencesInDoc leaves a reference glued to an address as text', () => {
  assert.deepStrictEqual(
    hits(refs.referencesInDoc(doc(block([text('WR-42 and WR-42http://x.test')])))),
    [['WR-42', 1, 6]],
  );
});
