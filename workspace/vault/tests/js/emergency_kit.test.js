// The kit is the only recovery path there will ever be. These tests pin what
// it carries - the norm's §7.2 list - and that producing it touches nothing
// outside this page.
const test = require('node:test');
const assert = require('node:assert');
const { loadScript } = require('../../../common/tests/js/loader');

// No fetch and no XMLHttpRequest in the context: a builder that reached the
// network would throw here rather than quietly work in production.
const ctx = loadScript(
  'workspace/vault/ui/static/vault/ui/js/vendor/vault-onboarding.js',
  {
    crypto: globalThis.crypto,
    TextEncoder: globalThis.TextEncoder,
    TextDecoder: globalThis.TextDecoder,
    btoa: globalThis.btoa,
    atob: globalThis.atob,
    Blob: globalThis.Blob,
    // jsPDF sniffs the environment as it loads; without these it throws
    // before a single line of our code runs.
    navigator: { userAgent: 'node', language: 'en-US' },
    document: {
      createElement: () => ({ style: {}, getContext: () => null }),
      createElementNS: () => ({ style: {} }),
      documentElement: { style: {} },
    },
  }
);

const SHEET = {
  title: 'Vault emergency kit',
  details: ['Account: demo@example.com', 'Server: https://workspace.example.com', 'Created: August 22, 2026'],
  keyLabel: 'Recovery key:',
  key: 'ABCD-EFGH-JKMN',
  warning: 'Nobody can recover what is inside. '.repeat(8).trim(),
};

// The lines the builder draws, read back from the page's content stream:
// jsPDF writes one `(text) Tj` per line, in Windows-1252, uncompressed.
async function printed(sheet) {
  const blob = ctx.vaultOnboardingTools.buildEmergencyKitPdf(sheet);
  const text = new TextDecoder('windows-1252').decode(await blob.arrayBuffer());
  return [...text.matchAll(/\(((?:\\.|[^\\)])*)\) Tj/g)].map((match) => match[1].replace(/\\(.)/g, '$1'));
}

test('the pdf is produced offline, and it is a pdf', () => {
  const blob = ctx.vaultOnboardingTools.buildEmergencyKitPdf(SHEET);
  assert.ok(blob.size > 0);
  assert.equal(blob.type, 'application/pdf');
});

test('every line of the sheet reaches the pdf, the recovery key included', async () => {
  const lines = await printed(SHEET);
  const above = [SHEET.title, ...SHEET.details, SHEET.keyLabel, SHEET.key];
  assert.deepStrictEqual(lines.slice(0, above.length), above);
  const warning = lines.slice(above.length);
  assert.ok(warning.length > 1, 'the warning runs off the page');
  assert.equal(warning.join(' '), SHEET.warning);
});

test('a sheet in French keeps its accents and its apostrophes', async () => {
  const title = 'Clé de récupération créée à l’étape précédente';
  assert.equal((await printed({ ...SHEET, title }))[0], title);
});

// --- the helper around the bundle: emergency_kit.js -------------------------

function helper(globals = {}) {
  const appended = [];
  const built = [];
  const helperCtx = loadScript('workspace/vault/ui/static/vault/ui/js/emergency_kit.js', {
    document: {
      createElement: () => ({}),
      head: { appendChild: (script) => appended.push(script) },
    },
    location: { origin: 'https://workspace.example.com' },
    downloadBlob: (blob, filename) => built.push({ blob, filename }),
    getUserLocale: () => 'en-US',
    getUserTimeZone: () => 'UTC',
    ...globals,
  });
  return { kit: helperCtx.vaultEmergencyKit, helperCtx, appended, built };
}

test('the key is grouped in blocks of four, the short last one included', () => {
  const { kit } = helper();
  assert.equal(kit.grouped('ABCDEFGHIJ'), 'ABCD-EFGH-IJ');
  assert.equal(kit.grouped(''), '');
});

// What download() hands to the builder, at 06:30 UTC on August 22.
function saved(globals = {}) {
  const sheets = [];
  const { kit, built } = helper({
    vaultOnboardingTools: { buildEmergencyKitPdf: (sheet) => { sheets.push(sheet); return 'pdf'; } },
    Date: class extends Date { constructor() { super('2026-08-22T06:30:00Z'); } },
    ...globals,
  });
  kit.download({ email: 'demo@example.com', secretText: 'ABCDEFGHJKMN' });
  return { sheet: JSON.parse(JSON.stringify(sheets[0])), built };
}

test('the kit carries every field the norm requires', () => {
  const { sheet, built } = saved();
  assert.deepStrictEqual(sheet.details, [
    'Account: demo@example.com',
    'Server: https://workspace.example.com',
    'Created: August 22, 2026',
  ]);
  assert.equal(sheet.key, 'ABCD-EFGH-JKMN');
  assert.deepStrictEqual(built, [{ blob: 'pdf', filename: 'vault-emergency-kit.pdf' }]);
});

test('the kit says out loud that nobody can recover the vault', () => {
  const { sheet } = saved();
  assert.match(sheet.warning, /recover/i);
  assert.match(sheet.warning, /nobody|no one/i);
});

test('a kit is dated by its owner\'s day, not by the day it is in UTC', () => {
  // The date is what tells two kits of one account apart. At 23:30 in Los
  // Angeles the UTC date is already tomorrow's.
  const { sheet } = saved({ getUserTimeZone: () => 'America/Los_Angeles' });
  assert.equal(sheet.details[2], 'Created: August 21, 2026');
});

test('the date is written in the language of the page', () => {
  const { sheet } = saved({ getUserLocale: () => 'fr' });
  assert.equal(sheet.details[2], 'Created: 22 août 2026');
});

test('the file is named in the language of the page', () => {
  const { built } = saved({
    gettext: (msgid) => ({ 'vault-emergency-kit': 'kit-de-secours-coffre' }[msgid] || msgid),
  });
  assert.equal(built[0].filename, 'kit-de-secours-coffre.pdf');
});

test('a page that already carries the bundle loads nothing', async () => {
  const { kit, appended } = helper({ vaultOnboardingTools: {} });
  await kit.load('/static/kit.js');
  assert.equal(appended.length, 0);
});

test('the bundle is fetched once, however many callers wait for it', async () => {
  const { kit, helperCtx, appended } = helper();
  const first = kit.load('/static/kit.js');
  const second = kit.load('/static/kit.js');
  assert.equal(appended.length, 1);
  assert.equal(appended[0].src, '/static/kit.js');
  helperCtx.vaultOnboardingTools = {};
  appended[0].onload();
  await Promise.all([first, second]);
});

test('a bundle that failed to load is tried again on the next call', async () => {
  const { kit, helperCtx, appended } = helper();
  const failed = kit.load('/static/kit.js');
  appended[0].onerror();
  await assert.rejects(failed, /failed to load/);
  const retried = kit.load('/static/kit.js');
  assert.equal(appended.length, 2);
  helperCtx.vaultOnboardingTools = {};
  appended[1].onload();
  await retried;
});

test('a script that loads without registering the builder is a failure', async () => {
  const { kit, appended } = helper();
  const pending = kit.load('/static/kit.js');
  appended[0].onload();
  await assert.rejects(pending, /did not register/);
});
