---
paths:
  - "workspace/**/tests/js/**"
---

# JavaScript unit tests

## JS unit tests

Frontend helpers are tested with Node's built-in test runner - no npm dependencies, no package.json:

```bash
node --test "workspace/*/tests/js/**/*.test.js"    # Node >= 22
```

- Test files live in `workspace/<module>/tests/js/<name>.test.js`, next to the module's Python tests. No `__init__.py` in `js/`, so Django test discovery ignores it.
- Production JS files are classic scripts (globals + `window.X = ...`), not ES modules - they can't be `require()`d. Load them through the shared loader (`workspace/common/tests/js/loader.js`), which executes the file in a `node:vm` context with browser-like `window === globalThis` semantics and returns the context:

```js
const { loadScript } = require('../../../common/tests/js/loader');
const ctx = loadScript('workspace/common/static/ui/js/uuid.js');
assert.equal(ctx.isValidUuid('...'), true);
```

- Only top-level `function`/`var` declarations and `window.X` assignments are reachable on the returned context; top-level `const`/`let` are not (global lexical scope). Test the public surface.
- If a script touches `document`/`fetch` at load time, pass stubs: `loadScript(path, { document: stub })`.
- **Cross-realm gotcha:** arrays/objects created inside the vm carry that realm's prototypes, so `assert.deepStrictEqual` fails its prototype check against test-side literals ("same structure but not reference-equal"). Normalize first: `Array.from(ctx.fn(...))` or `{ ...result }`.
- **Cross-realm, the dangerous half:** it is not only assertions. A value built on the test side and passed *into* the vm carries the outer realm's prototypes, and a bundled library that branches on `constructor === Array` (or any other identity check against a built-in) then takes a different path than it would in a browser - same input, different output, silently. We hit this with `cbor-x`, which fell through to its iterator branch and emitted indefinite-length CBOR arrays that a browser encodes with a definite length; the suite reported 142 failures that did not exist in production. **When the test feeds data to the bundle, build that data inside the vm:** pass the JSON as a string through `extraGlobals` and parse it in the context (`vm.runInContext('JSON.parse(__text)', ctx)`), rather than parsing on the test side. If the output has to match a browser byte for byte, assert it in a real browser too - see `workspace/vault/tests/e2e/test_crypto_browser.py`.
- CI runs them all in the `js` job of `.github/workflows/tests.yml`.
