// Reproducibility checks on the frontend build project (scripts/frontend),
// which emits every vendored asset: Alpine, the Milkdown editor and its theme
// CSS, the Tailwind stylesheet. Per-artifact integrity lives in the sibling
// *_bundle.test.js files.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const PROJECT = path.join(__dirname, '..', '..', '..', '..', 'scripts', 'frontend');
const MANIFEST = path.join(PROJECT, 'package.json');

test('versions are pinned exactly', () => {
  const manifest = JSON.parse(fs.readFileSync(MANIFEST, 'utf8'));
  const deps = { ...manifest.dependencies, ...manifest.devDependencies };
  assert.ok(Object.keys(deps).length > 0, 'no dependencies declared');
  for (const [name, range] of Object.entries(deps)) {
    assert.match(
      range, /^\d+\.\d+\.\d+$/,
      `${name} is "${range}": a floating version makes the bundles non-reproducible`
    );
  }
});

test('the dependency lockfile is committed', () => {
  assert.ok(
    fs.existsSync(path.join(PROJECT, 'package-lock.json')),
    'package-lock.json missing: rebuilds would not be reproducible'
  );
});

test('a single build script regenerates every artifact', () => {
  const scripts = JSON.parse(fs.readFileSync(MANIFEST, 'utf8')).scripts;
  // The rebuild workflow and the docs only know `npm run build`; a per-artifact
  // script that is not chained into it would silently go stale.
  const chained = scripts.build.split('&&').map((s) => s.trim());
  for (const name of Object.keys(scripts).filter((s) => s.startsWith('build:'))) {
    assert.ok(chained.includes(`npm run ${name}`), `${name} is not part of \`npm run build\``);
  }
});

test('the image build copies every file the stylesheet build runs', () => {
  // The Dockerfile's css-builder stage copies the build project file by
  // file, then runs build:css: a script or a plugin added to that build and
  // not to the COPY fails the image build, and nothing else.
  const scripts = JSON.parse(fs.readFileSync(MANIFEST, 'utf8')).scripts;
  const entry = fs.readFileSync(path.join(PROJECT, 'input.css'), 'utf8');
  const needed = [
    'input.css',
    ...Array.from(scripts['build:css'].matchAll(/\bnode\s+(\S+)/g), (match) => match[1]),
    ...Array.from(entry.matchAll(/@plugin\s+"\.\/([^"]+)"/g), (match) => match[1]),
  ];
  assert.ok(needed.length >= 3, 'build:css no longer names its script, or input.css its plugin');
  const dockerfile = fs.readFileSync(path.join(PROJECT, '..', '..', 'Dockerfile'), 'utf8');
  const stage = dockerfile.slice(
    dockerfile.indexOf('AS css-builder'),
    dockerfile.indexOf('npm run build:css'),
  );
  for (const file of needed) {
    assert.ok(
      stage.includes(`scripts/frontend/${file}`),
      `the css-builder stage of the Dockerfile does not copy scripts/frontend/${file}`,
    );
  }
});
