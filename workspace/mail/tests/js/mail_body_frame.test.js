'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { loadScript } = require('../../../common/tests/js/loader');

const ctx = loadScript('workspace/mail/ui/static/mail/ui/js/mail_body_frame.js');
const { mailFrameCsp, mailFrameDocument } = ctx;

function cspOf(doc) {
  return /<meta http-equiv="Content-Security-Policy" content="([^"]*)">/.exec(doc)[1];
}

test('the frame blocks remote images and every other fetch by default', () => {
  const csp = mailFrameCsp(false);
  assert.match(csp, /default-src 'none'/);
  assert.match(csp, /img-src data:(;|$)/);
  assert.doesNotMatch(csp, /https:/);
});

test('allowing images opens img-src to the network and nothing else', () => {
  const csp = mailFrameCsp(true);
  assert.match(csp, /img-src data: https: http:/);
  assert.match(csp, /default-src 'none'/);
  assert.match(csp, /form-action 'none'/);
});

test('the message own pictures load without consent, from its attachments only', () => {
  const csp = mailFrameCsp(false, { origin: 'https://ws.example' });
  assert.match(csp, /img-src data: https:\/\/ws\.example\/api\/v1\/mail\/attachments\/(;|$)/);
  assert.doesNotMatch(csp, /'self'/);
});

test('allowing images keeps the attachments source next to the network', () => {
  const csp = mailFrameCsp(true, { origin: 'http://127.0.0.1:8123' });
  assert.match(csp, /img-src data: http:\/\/127\.0\.0\.1:8123\/api\/v1\/mail\/attachments\/ https: http:/);
});

test('an origin that is not one adds no source', () => {
  for (const origin of ['null', 'https://a.example" onload="x', 'https://a.example/path', '']) {
    assert.match(mailFrameCsp(false, { origin }), /img-src data:;/);
  }
});

test('the document carries the attachments source', () => {
  const doc = mailFrameDocument('', { origin: 'https://ws.example' });
  assert.equal(cspOf(doc), mailFrameCsp(false, { origin: 'https://ws.example' }));
});

test('the policy is in the head, before the body it governs', () => {
  const doc = mailFrameDocument('<p>Hello</p>', { allowImages: false });
  const head = doc.slice(0, doc.indexOf('<body>'));
  assert.equal(cspOf(head), mailFrameCsp(false));
  assert.ok(doc.endsWith('<body><p>Hello</p></body></html>'));
});

test('links default to a new tab', () => {
  assert.match(mailFrameDocument(''), /<base target="_blank">/);
});

test('theme colors and color scheme reach the frame stylesheet', () => {
  const doc = mailFrameDocument('', {
    theme: { color: 'rgb(1, 2, 3)', link: 'oklch(60% 0.2 250)', colorScheme: 'dark', fontFamily: 'Inter' },
  });
  assert.match(doc, /color-scheme: dark; color: rgb\(1, 2, 3\); font-family: Inter;/);
  assert.match(doc, /a \{ color: oklch\(60% 0\.2 250\);/);
});

test('a theme value cannot close the style element or add a rule', () => {
  const doc = mailFrameDocument('', {
    theme: { color: 'red</style><img src=x>', fontFamily: 'x; } body { display: none' },
  });
  assert.equal(doc.match(/<\/style>/g).length, 1);
  assert.doesNotMatch(doc, /<img/);
  // What is left stays one invalid value inside the :root rule.
  const root = doc.split('\n').find((line) => line.startsWith(':root'));
  assert.equal(root.match(/[{}]/g).join(''), '{}');
});

// ----- The open message -----
//
// The reader works on messageDetail: a row of the list with its `body`
// ({text, html, has_remote_images, embedded_attachments}) next to it.

const SENDER = "o'brien+news@example.org";

function makeReader(messageDetail, { answer = () => ({ ok: true, status: 204 }) } = {}) {
  const readerCtx = loadScript('workspace/mail/ui/static/mail/ui/js/mail_body_frame.js', {
    location: { origin: 'https://ws.example' },
    getComputedStyle: () => ({ color: '', colorScheme: '', fontFamily: '', getPropertyValue: () => '' }),
  });
  const requests = [];
  const app = readerCtx.mailBodyFrameMixin();
  Object.assign(app, {
    messageDetail,
    messages: [],
    imagesShownFor: null,
    async _fetch(url, opts = {}) {
      requests.push({ url, method: opts.method || 'GET', hasBody: 'body' in opts });
      return answer();
    },
  });
  return { app, requests };
}

const opened = (extra = {}) => ({
  uuid: 'msg-1',
  from_address: { name: 'Sean', email: SENDER },
  is_sender_trusted: false,
  attachments: [],
  body: { text: 'Hello', html: '<p>Hello</p>', has_remote_images: true, embedded_attachments: [] },
  ...extra,
});

test('the frame renders the HTML of the body, images blocked until allowed', () => {
  const { app } = makeReader(opened());
  const frame = { srcdoc: '', parentElement: {} };

  app.renderMailBody(frame);

  assert.ok(frame.srcdoc.endsWith('<body><p>Hello</p></body></html>'));
  assert.equal(cspOf(frame.srcdoc), mailFrameCsp(false, { origin: 'https://ws.example' }));
});

test('a trusted sender, or images shown for this message, opens the frame to them', () => {
  const trusted = makeReader(opened({ is_sender_trusted: true })).app;
  assert.equal(trusted.mailImagesAllowed(), true);

  const { app } = makeReader(opened());
  assert.equal(app.mailImagesAllowed(), false);
  app.showMailImages();
  assert.equal(app.mailImagesAllowed(), true);
  const frame = { srcdoc: '', parentElement: {} };
  app.renderMailBody(frame);
  assert.equal(cspOf(frame.srcdoc), mailFrameCsp(true, { origin: 'https://ws.example' }));

  // Shown for another message: this one stays blocked.
  app.messageDetail = opened({ uuid: 'msg-2' });
  assert.equal(app.mailImagesAllowed(), false);
});

test('the attachments the body shows as pictures are left out of the list', () => {
  const { app } = makeReader(opened({
    attachments: [{ uuid: 'logo' }, { uuid: 'invoice' }],
    body: { text: '', html: '<img src="/api/v1/mail/attachments/logo/content">', embedded_attachments: ['logo'] },
  }));

  assert.equal(app.hasEmbeddedImages(), true);
  assert.deepEqual(Array.from(app.listedAttachments(), (a) => a.uuid), ['invoice']);
});

test('a body that embeds nothing lists every attachment', () => {
  const { app } = makeReader(opened({ attachments: [{ uuid: 'logo' }, { uuid: 'invoice' }] }));

  assert.equal(app.hasEmbeddedImages(), false);
  assert.deepEqual(Array.from(app.listedAttachments(), (a) => a.uuid), ['logo', 'invoice']);
});

test('trusting a sender is a PUT on its encoded address, with no body', async () => {
  const { app, requests } = makeReader(opened());
  app.messages = [
    { uuid: 'msg-1', from_address: { email: SENDER }, is_sender_trusted: false },
    { uuid: 'msg-2', from_address: { email: SENDER }, is_sender_trusted: false },
    { uuid: 'msg-3', from_address: { email: 'someone@else.example' }, is_sender_trusted: false },
  ];

  await app.trustMailSender();

  assert.deepEqual(requests, [{
    url: "/api/v1/mail/trusted-senders/o'brien%2Bnews%40example.org",
    method: 'PUT',
    hasBody: false,
  }]);
  assert.equal(app.messageDetail.is_sender_trusted, true);
  assert.deepEqual(app.messages.map((m) => m.is_sender_trusted), [true, true, false]);
});

test('distrusting is a DELETE on the same address, and blocks the images again', async () => {
  const { app, requests } = makeReader(opened({ is_sender_trusted: true }));
  app.messages = [
    { uuid: 'msg-1', from_address: { email: SENDER }, is_sender_trusted: true },
    { uuid: 'msg-3', from_address: { email: 'someone@else.example' }, is_sender_trusted: true },
  ];
  app.showMailImages();

  await app.distrustMailSender();

  assert.deepEqual(requests, [{
    url: "/api/v1/mail/trusted-senders/o'brien%2Bnews%40example.org",
    method: 'DELETE',
    hasBody: false,
  }]);
  assert.deepEqual(app.messages.map((m) => m.is_sender_trusted), [false, true]);
  assert.equal(app.mailImagesAllowed(), false);
});

test('a refused trust changes nothing', async () => {
  const { app } = makeReader(opened(), { answer: () => ({ ok: false, status: 400 }) });
  app.messages = [{ uuid: 'msg-1', from_address: { email: SENDER }, is_sender_trusted: false }];

  await app.trustMailSender();

  assert.equal(app.messageDetail.is_sender_trusted, false);
  assert.equal(app.messages[0].is_sender_trusted, false);
});

test('a message without a sender address asks nothing', async () => {
  const { app, requests } = makeReader(opened({ from_address: null }));

  await app.trustMailSender();

  assert.deepEqual(requests, []);
});
