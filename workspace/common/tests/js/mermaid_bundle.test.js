// The vendored Mermaid bundle <mermaid-diagram> draws with, and how it dresses
// a drawing. Mermaid 13 draws without a DOM, so the artifact the pages load is
// run here as it is: a rebuild that drops a chunk, a bump that changes what a
// drawing is made of or a theme rule that stops applying fails here.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const REPO_ROOT = path.join(__dirname, '..', '..', '..', '..');
const VENDOR = path.join(REPO_ROOT, 'workspace', 'common', 'static', 'ui', 'js', 'vendor', 'mermaid');
const ENTRY = path.join(VENDOR, 'mermaid-diagram.js');

// The colours of the app's default light theme, as the element reads them.
const LIGHT = {
  surface: '#ffffff',
  ink: '#18181b',
  primary: '#422ad5',
  secondary: '#f43098',
  warning: '#fcb700',
  error: '#ff627d',
};
const FLOWCHART = 'flowchart LR\n  A[Draft] --> B{Reviewed?}\n  B -- Yes --> C[Published]\n  B -- No --> A';
const SEQUENCE = 'sequenceDiagram\n  participant A as Alice\n  participant B as Bob\n  participant C as Carol\n  A->>B: Hello\n  B->>C: Hello';
const PIE = 'pie title Tasks\n  "To do" : 12\n  "Doing" : 5\n  "Done" : 23';
const GANTT = 'gantt\n  dateFormat YYYY-MM-DD\n  section Chat\n  Blocks :a1, 2026-12-21, 5d\n  Themes :after a1, 3d\n  section Agents\n  Drawings :2027-01-04, 6d';

let bundle = null;
function renderDiagram(text, options) {
  bundle = bundle || import(pathToFileURL(ENTRY).href);
  return bundle.then((module) => module.renderDiagram(text, options));
}

test('the split chunks the entry and its chunks import all exist', () => {
  assert.ok(fs.existsSync(ENTRY), `missing artifact: ${ENTRY}`);
  const files = fs.readdirSync(VENDOR).filter((name) => name.endsWith('.js'));
  assert.ok(files.length > 1, 'no chunk next to the entry: was it built with --splitting?');
  for (const file of files) {
    const source = fs.readFileSync(path.join(VENDOR, file), 'utf8');
    for (const [, chunk] of source.matchAll(/["']\.\/(chunk-[A-Z0-9]+\.js)["']/g)) {
      assert.ok(fs.existsSync(path.join(VENDOR, chunk)), `${file} imports the missing ${chunk}`);
    }
  }
});

test('a drawing is a standalone SVG an image can show', async () => {
  const { svg, width, height } = await renderDiagram(FLOWCHART, { colors: LIGHT });
  assert.match(svg, /^<svg[^>]* xmlns="http:\/\/www\.w3\.org\/2000\/svg"/);
  assert.ok(width > 0 && height > 0, 'no size to lay the image out with');
  // Shown through an <img>: a custom property of the page never reaches it,
  // and nothing in it may need a script or a stylesheet.
  assert.doesNotMatch(svg, /var\(--/, 'a colour is left to a custom property of the page');
  assert.doesNotMatch(svg, /<script|<style|<foreignObject/i);
});

test('a drawing wears the colours it is handed', async () => {
  const { svg } = await renderDiagram(FLOWCHART, { colors: LIGHT });
  assert.ok(svg.includes(LIGHT.ink), 'the ink is not the page\'s');
  assert.ok(svg.includes(LIGHT.primary), 'the nodes are not outlined in the primary colour');
  assert.ok(svg.includes(LIGHT.surface), 'the labels do not sit on the page\'s surface');
});

test('boxes standing side by side share one colour', async () => {
  // Left to itself Mermaid gives each lane a colour of its palette.
  const { svg } = await renderDiagram(SEQUENCE, { colors: LIGHT });
  const strokes = new Set(
    Array.from(svg.matchAll(/<rect[^>]* stroke="(#[0-9a-f]{6})"/gi), (match) => match[1].toLowerCase()),
  );
  assert.deepStrictEqual([...strokes], [LIGHT.primary]);
});

test('the slices of a pie take the series colours, in order', async () => {
  const { svg } = await renderDiagram(PIE, { colors: LIGHT });
  const first = svg.indexOf('#257de0');
  const second = svg.indexOf('#f47230');
  assert.ok(first !== -1 && second !== -1, 'a series colour is missing');
  assert.ok(first < second, 'the series colours come out of order');
});

test('a border too close to its surface is pulled towards the ink', async () => {
  // A mint on cream: drawn as it is, the outline of a node would not show.
  const pale = { ...LIGHT, surface: '#faf7f5', ink: '#291334', primary: '#fdf6f0' };
  const { svg } = await renderDiagram(FLOWCHART, { colors: pale });
  assert.ok(!svg.includes(`stroke="${pale.primary}"`), 'a border is drawn in a colour its surface hides');
});

test('a graph tightens itself to the room it has, a schedule keeps its width', async () => {
  const room = 300;
  const graph = await renderDiagram(FLOWCHART, { colors: LIGHT, width: room });
  assert.ok(graph.width <= room, `a graph ${graph.width} wide in a room of ${room}`);
  const schedule = await renderDiagram(GANTT, { colors: LIGHT, width: room });
  assert.ok(schedule.width > room, 'a schedule was squeezed into the room, where its labels collide');
});

test('markup written in a label stays text', async () => {
  const text = 'flowchart LR\n  A["<img src=x onerror=alert(1)>"] --> B["<script>alert(2)</script>"]';
  const { svg } = await renderDiagram(text, { colors: LIGHT });
  assert.doesNotMatch(svg, /<img|<script/i);
});

test('a text that is no diagram is refused with what is wrong', async () => {
  await assert.rejects(renderDiagram('flowchart TD\n  A -->', { colors: LIGHT }), { code: 'SYNTAX' });
  await assert.rejects(renderDiagram('just a sentence', { colors: LIGHT }), { code: 'UNSUPPORTED_DIAGRAM' });
});
