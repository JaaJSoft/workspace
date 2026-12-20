// Mermaid, behind the one function <mermaid-diagram> calls. Each diagram type
// is a chunk of its own: a page downloads the types it draws.
import mermaid from 'mermaid';

/**
 * Diagram text in, a standalone SVG document out.
 *
 * The colours are written as literal values, not as custom properties of the
 * page: the drawing is shown through an <img>, which no page style reaches.
 * `background` is the colour of the surface it will sit on, and `width` the
 * room it has there, which a graph tightens itself to fit.
 * Rejects with Mermaid's error when the text is no diagram.
 */
export async function renderDiagram(text, { dark = false, width, background } = {}) {
  const config = {
    theme: dark ? 'dark' : 'default',
    output: { cssVariables: false },
  };
  if (background) config.themeVariables = { background };
  const options = { config };
  if (width > 0) options.availableWidth = width;
  const result = await mermaid.render(undefined, text, options);
  return { svg: result.svg, width: result.width, height: result.height };
}
