/**
 * Takes daisyUI's theme-controller selectors out of the built stylesheet.
 *
 * daisyUI writes every theme as
 *   :root:has(input.theme-controller[value=<theme>]:checked),[data-theme=<theme>]
 * so that a checkbox alone can switch themes. The app never renders such a
 * checkbox: a theme is the data-theme attribute of <html>. The selectors still
 * cost: a browser cannot rule a :has() out while it restyles the root, so each
 * one walks the whole document every time a checkbox anywhere is ticked - 27
 * walks of a 160,000-element folder listing, some 400 ms a click. daisyUI has
 * no option to leave them out, hence this pass over its output.
 *
 * Usage: node strip-theme-controller.mjs <stylesheet>
 */
import { readFileSync, writeFileSync } from 'node:fs';

const SELECTOR = /:root:has\(input\.theme-controller\[value=[^\]]+\]:checked\),/g;

const file = process.argv[2];
const css = readFileSync(file, 'utf8');
const stripped = css.replace(SELECTOR, '');

// Each theme shares its rule with [data-theme=<theme>], so only the selector
// goes. Anything left means daisyUI changed how it writes them.
if (stripped === css || stripped.includes('theme-controller')) {
  console.error(`${file}: the theme-controller selectors are not where daisyUI used to write them`);
  process.exit(1);
}
writeFileSync(file, stripped);
