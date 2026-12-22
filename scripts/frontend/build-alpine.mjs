/**
 * Builds the vendored Alpine bundle: Alpine, its plugins and alpine-ajax.
 *
 * alpine-ajax keeps every target of a request in a Map (PendingTargets) until
 * that target is rendered, then deletes the element the merge returned - not
 * the one it planned. The default `replace` strategy returns the new element,
 * so the replaced one stays in the Map for the life of the page, with the
 * response it was rendered from and every node it held: each swap of a
 * listing, a panel or a message list leaks the previous one. A target removed
 * because the response lacked it leaks the same way.
 *
 * The edits below delete the planned target as well. Each must match the
 * published source exactly once, so a release that changes these lines fails
 * the build: check whether it frees the replaced target itself, then update
 * the edits or drop them.
 *
 * A request that fails before it is answered leaks as well: its targets stay
 * busy, and its promise in RequestCache fails every later request of its URL.
 * The next edit lets both go.
 *
 * The last edit is about what a page renders: alpine-ajax fetches any URL and
 * merges the answer as markup, another site's included. Only this one's is.
 *
 * Usage: node build-alpine.mjs
 */
import { readFile, writeFile } from 'node:fs/promises';
import * as esbuild from 'esbuild';

const ALPINE_AJAX_SOURCE = /[\\/]@imacrayon[\\/]alpine-ajax[\\/]dist[\\/]module\.esm\.js$/;

const ALPINE_AJAX_EDITS = [
  [
    '      target = await merge(strategy, target, content);\n',
    '      let planned = target;\n' +
      '      target = await merge(strategy, target, content);\n' +
      '      PendingTargets.delete(planned);\n',
  ],
  [
    '        return target.remove();\n',
    '        PendingTargets.delete(target);\n' +
      '        return target.remove();\n',
  ],
  [
    '    response.headers = r.headers;\n  });\n',
    '    response.headers = r.headers;\n' +
      '  }).catch((error) => {\n' +
      '    RequestCache.delete(request.action);\n' +
      '    PendingTargets.purge(response);\n' +
      '    throw error;\n' +
      '  });\n',
  ],
  // `mode` stops a request, or a redirect of one, before it leaves; a `data:`
  // URL goes through it, and has no origin.
  [
    '    pending = fetch(request.action, request).then(async (r) => {\n',
    '    pending = fetch(request.action, { ...request, mode: "same-origin" }).then(async (r) => {\n' +
      '      if (new URL(r.url).origin !== window.location.origin) {\n' +
      '        throw new TypeError("alpine-ajax: refused to render another origin");\n' +
      '      }\n',
  ],
];

const edited = new Set();

const releasePlannedTargets = {
  name: 'alpine-ajax-release-planned-targets',
  setup(build) {
    build.onLoad({ filter: ALPINE_AJAX_SOURCE }, async (args) => {
      let source = await readFile(args.path, 'utf8');
      for (const [from, to] of ALPINE_AJAX_EDITS) {
        const found = source.split(from).length - 1;
        if (found !== 1) {
          throw new Error(
            `alpine-ajax: expected the line ${JSON.stringify(from)} once, found it ${found} times`,
          );
        }
        source = source.replace(from, () => to);
      }
      edited.add(args.path);
      return { contents: source, loader: 'js' };
    });
  },
};

const result = await esbuild.build({
  entryPoints: ['alpine-bundle.js'],
  bundle: true,
  format: 'iife',
  minify: true,
  target: 'es2022',
  outfile: '../../workspace/common/static/ui/js/vendor/alpine/alpine.js',
  plugins: [releasePlannedTargets],
  write: false,
  logLevel: 'info',
});

// alpine-ajax resolving to another file than the one edited would ship it
// unpatched without a word: nothing is written then.
if (edited.size !== 1) {
  throw new Error('alpine-ajax was bundled from another file than the one this build patches');
}
for (const file of result.outputFiles) {
  await writeFile(file.path, file.contents);
}
