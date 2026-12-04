// Integrity checks on the vendored jxl-oxide-wasm build, copied out of the
// npm tarball by scripts/frontend/vendor-copy.mjs. The image viewer imports
// the module on the first JPEG XL the browser cannot show, and the module
// fetches its WASM from the file sitting next to it.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const REPO_ROOT = path.join(__dirname, '..', '..', '..', '..');
const VENDOR = path.join(
  REPO_ROOT, 'workspace', 'files', 'ui', 'static', 'files', 'ui', 'js', 'vendor', 'jxl-oxide-wasm'
);
const MODULE = path.join(VENDOR, 'jxl_oxide_wasm.js');
const WASM = path.join(VENDOR, 'jxl_oxide_wasm_bg.wasm');

// A 6x4 image of (200, 60, 40), encoded losslessly by libjxl 0.13 (cjxl
// through imagecodecs.jpegxl_encode): a bare codestream.
const TINY_JXL = Buffer.from(
  'ff0a184010090800010068004b188b15c209635cd8fb00e2700000404f003100806300000000',
  'hex'
);

test('the module loads its WASM from the file next to it', () => {
  for (const file of [MODULE, WASM]) {
    assert.ok(fs.existsSync(file), `missing artifact: ${file}`);
  }
  const src = fs.readFileSync(MODULE, 'utf8');
  assert.match(
    src,
    /new URL\('jxl_oxide_wasm_bg\.wasm', import\.meta\.url\)/,
    'WASM no longer fetched from ./jxl_oxide_wasm_bg.wasm'
  );
  assert.match(src, /export \{ initSync, __wbg_init as default \}/, 'init exports missing');
});

test('the WASM binary is copied as bytes', () => {
  const wasm = fs.readFileSync(WASM);
  assert.deepStrictEqual([...wasm.subarray(0, 4)], [0x00, 0x61, 0x73, 0x6d]);
});

test('nothing is fetched from elsewhere', () => {
  const src = fs.readFileSync(MODULE, 'utf8');
  assert.doesNotMatch(src, /https?:\/\//, 'remote URL left in the vendored build');
  assert.doesNotMatch(src, /sourceMappingURL/, 'source map reference left in');
});

test('it renders a JPEG XL to a PNG of the same size', async () => {
  const { initSync, JxlImage } = await import(pathToFileURL(MODULE).href);
  initSync({ module: fs.readFileSync(WASM) });

  const image = new JxlImage();
  image.feedBytes(new Uint8Array(TINY_JXL));
  assert.ok(image.tryInit(), 'header not parsed');
  // encodeToPng() consumes the render result: nothing is left to free.
  const png = Buffer.from(image.render().encodeToPng());
  image.free();

  assert.deepStrictEqual([...png.subarray(0, 8)], [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  // IHDR, the first chunk: width and height, big-endian.
  assert.deepStrictEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [6, 4]);
});
