/**
 * Copies published builds into the static tree, byte for byte.
 *
 * A copy, not a bundle: identical bytes are what let a *_bundle.test.js check
 * an artifact against the digest the published build carries. Libraries that
 * ship a self-contained global build (FullCalendar, luxon, Cropper, Lucide, heic-to,
 * Leaflet, Supercluster), libraw-wasm's module and worker, jxl-oxide-wasm's
 * module, and plain data files go through here; everything else is an esbuild entry.
 *
 * The one edit is a trailing sourceMappingURL comment. collectstatic's
 * manifest storage resolves that reference at deploy time and fails the whole
 * command over a map we do not ship.
 *
 * Usage: node vendor-copy.mjs <set> [<set>...]
 */
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, extname } from 'node:path';

const WORKSPACE = '../../workspace';

const SETS = {
  lucide: [
    [
      'node_modules/lucide/dist/umd/lucide.min.js',
      `${WORKSPACE}/common/static/ui/js/vendor/lucide/lucide.js`,
    ],
  ],
  calendar: [
    [
      'node_modules/fullcalendar/index.global.min.js',
      `${WORKSPACE}/calendar/ui/static/calendar/ui/js/vendor/fullcalendar/fullcalendar.js`,
    ],
    [
      'node_modules/luxon/build/global/luxon.min.js',
      `${WORKSPACE}/calendar/ui/static/calendar/ui/js/vendor/fullcalendar/luxon.js`,
    ],
    [
      'node_modules/@fullcalendar/luxon3/index.global.min.js',
      `${WORKSPACE}/calendar/ui/static/calendar/ui/js/vendor/fullcalendar/luxon3.js`,
    ],
  ],
  cropper: [
    [
      'node_modules/cropperjs/dist/cropper.min.js',
      `${WORKSPACE}/users/ui/static/users/ui/js/vendor/cropper/cropper.js`,
    ],
    [
      'node_modules/cropperjs/dist/cropper.min.css',
      `${WORKSPACE}/users/ui/static/users/ui/css/vendor/cropper/cropper.css`,
    ],
  ],
  // HEIC decoder (libheif in WASM) for browsers that cannot show HEIC photos.
  heic: [
    [
      'node_modules/heic-to/dist/iife/heic-to.js',
      `${WORKSPACE}/files/ui/static/files/ui/js/vendor/heic-to/heic-to.js`,
    ],
  ],
  // RAW decoder (LibRaw in WASM) for the camera RAW photos no browser shows.
  // An ES module that starts its worker from its own URL: the four files stay
  // side by side.
  libraw: ['index.js', 'worker.js', 'libraw.js', 'libraw.wasm'].map((file) => [
    `node_modules/libraw-wasm/dist/${file}`,
    `${WORKSPACE}/files/ui/static/files/ui/js/vendor/libraw-wasm/${file}`,
  ]),
  // JPEG XL decoder (jxl-oxide in WASM) for the browsers that show no JPEG XL.
  // An ES module that fetches its WASM from its own URL: the two files stay
  // side by side.
  jxl: ['jxl_oxide_wasm.js', 'jxl_oxide_wasm_bg.wasm'].map((file) => [
    `node_modules/jxl-oxide-wasm/${file}`,
    `${WORKSPACE}/files/ui/static/files/ui/js/vendor/jxl-oxide-wasm/${file}`,
  ]),
  // The map of a photo's location in the properties panel. leaflet.css points
  // at its images by relative url(), which collectstatic resolves: they must
  // sit next to it.
  leaflet: [
    [
      'node_modules/leaflet/dist/leaflet.js',
      `${WORKSPACE}/photos/ui/static/photos/ui/js/vendor/leaflet/leaflet.js`,
    ],
    [
      'node_modules/leaflet/dist/leaflet.css',
      `${WORKSPACE}/photos/ui/static/photos/ui/css/vendor/leaflet/leaflet.css`,
    ],
    ...['layers.png', 'layers-2x.png', 'marker-icon.png'].map((image) => [
      `node_modules/leaflet/dist/images/${image}`,
      `${WORKSPACE}/photos/ui/static/photos/ui/css/vendor/leaflet/images/${image}`,
    ]),
  ],
  // Groups the photos of the library map (photos/ui/js/library_map.js) by
  // what lands close together on screen, at each zoom.
  supercluster: [
    [
      'node_modules/supercluster/dist/supercluster.min.js',
      `${WORKSPACE}/photos/ui/static/photos/ui/js/vendor/supercluster/supercluster.js`,
    ],
  ],
  'emoji-data': [
    [
      'node_modules/emoji-picker-element-data/en/emojibase/data.json',
      `${WORKSPACE}/chat/ui/static/chat/ui/js/vendor/emoji-picker/data.json`,
    ],
  ],
};

// Copied as bytes: reading them as text would mangle them.
const BINARY_EXTENSIONS = new Set(['.png', '.wasm']);

// `//# sourceMappingURL=x.map` in JS, `/*# sourceMappingURL=x.map */` in CSS.
const SOURCE_MAP_COMMENT = /\r?\n(?:\/\/# sourceMappingURL=\S*|\/\*# sourceMappingURL=\S* \*\/)\r?\n?$/;

const requested = process.argv.slice(2);
if (requested.length === 0) {
  throw new Error(`usage: node vendor-copy.mjs <set>; sets: ${Object.keys(SETS).join(', ')}`);
}

for (const name of requested) {
  const files = SETS[name];
  if (!files) throw new Error(`unknown set "${name}"; sets: ${Object.keys(SETS).join(', ')}`);
  for (const [source, target] of files) {
    mkdirSync(dirname(target), { recursive: true });
    if (BINARY_EXTENSIONS.has(extname(source))) {
      copyFileSync(source, target);
    } else {
      const published = readFileSync(source, 'utf8');
      writeFileSync(target, published.replace(SOURCE_MAP_COMMENT, '\n'));
    }
    console.log(`vendored ${source} -> ${target}`);
  }
}
