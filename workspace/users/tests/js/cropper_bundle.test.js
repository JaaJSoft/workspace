// Integrity checks on the vendored Cropper.js build, copied out of the npm
// tarball by scripts/frontend/vendor-copy.mjs. users/ui/js/avatar_cropper.js
// reads the `Cropper` global from a classic script. The elements carry their
// own styles: there is no stylesheet to ship.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const REPO_ROOT = path.join(__dirname, '..', '..', '..', '..');
const STATIC = path.join(REPO_ROOT, 'workspace', 'users', 'ui', 'static', 'users', 'ui');
const SCRIPT = path.join(STATIC, 'js', 'vendor', 'cropper', 'cropper.js');
const MANIFEST = path.join(REPO_ROOT, 'scripts', 'frontend', 'package.json');

const pinned = JSON.parse(fs.readFileSync(MANIFEST, 'utf8')).dependencies.cropperjs;
// The space after the version: "v2.3.1 " cannot match "v2.3.10".
const banner = `Cropper.js v${pinned} `;

test('the script is the pinned UMD build', () => {
  assert.ok(fs.existsSync(SCRIPT), `missing artifact: ${SCRIPT}`);
  const src = fs.readFileSync(SCRIPT, 'utf8');
  assert.ok(src.includes(banner), 'version banner does not match the pinned cropperjs');
  // Loaded without type="module" on pages with no AMD loader: the UMD
  // wrapper must fall through to the global assignment.
  assert.match(src, /typeof define&&define\.amd/, 'UMD wrapper missing');
  assert.doesNotMatch(src, /^\s*(import|export)[\s{*]/m, 'ESM declaration found');
});

test('the script references no source map', () => {
  assert.doesNotMatch(
    fs.readFileSync(SCRIPT, 'utf8'), /sourceMappingURL/, 'source map reference left in'
  );
});
