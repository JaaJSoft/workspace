// Mermaid, behind the one function <mermaid-diagram> calls. Each diagram type
// is a chunk of its own: a page downloads the types it draws.
import mermaid from 'mermaid';

// Colours that tell series apart (the slices of a pie, the lines of a chart,
// the branches of a mind map): eight hues in an order that keeps neighbours
// apart for a colour-blind reader, stepped once for a light surface and once
// for a dark one. They do not follow the page's theme: a theme names three
// hues at most, and nothing says they can be told from one another.
const SERIES = {
  light: ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'],
  dark: ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'],
};
// Mermaid reads up to twelve slots of a palette, and draws a slot past its end
// in the text colour.
const PALETTE_SLOTS = 12;
// The least contrast with its surface a line needs to be seen.
const STROKE_CONTRAST = 2.2;
// Types laid out along an axis of time: squeezed into a narrow room, their
// labels run into one another. They keep their own width, and the page scrolls.
const KEEPS_ITS_WIDTH = new Set(['gantt']);

function channels(hex) {
  const value = Number.parseInt(hex.slice(1), 16);
  return [(value >> 16) & 255, (value >> 8) & 255, value & 255];
}

/** `amount` (0 to 1) of colour `a` over colour `b`, both `#rrggbb`. */
function mix(a, b, amount) {
  const [from, to] = [channels(a), channels(b)];
  const blended = from.map((channel, i) => Math.round(channel * amount + to[i] * (1 - amount)));
  return '#' + blended.map((channel) => channel.toString(16).padStart(2, '0')).join('');
}

function luminance(hex) {
  const [r, g, b] = channels(hex).map((channel) => {
    const value = channel / 255;
    return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a, b) {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (light + 0.05) / (dark + 0.05);
}

/**
 * `colour`, pulled towards `ink` until a line drawn in it shows on `surface`.
 * A theme's hue can sit next to its own surface (a mint on cream, a navy on
 * black), where a border in it would not be seen.
 */
function legible(colour, surface, ink) {
  let shown = colour;
  for (let step = 0; step < 8 && contrast(shown, surface) < STROKE_CONTRAST; step += 1) {
    shown = mix(ink, shown, 0.2);
  }
  return shown;
}

/**
 * How a diagram wears the page's colours.
 *
 * What holds a diagram together follows the theme: its surface, its ink, its
 * lines, and every box (a node, a lane of a sequence, an entity of a model)
 * tinted with the primary colour, a group staying a shade of the surface.
 * What tells series apart comes from SERIES.
 */
function themeVariables({ surface, ink, primary, secondary, warning, error }, dark, font) {
  const tint = (colour, amount) => mix(colour, surface, amount);
  const stroke = (colour) => legible(colour, surface, ink);
  const wash = dark ? 0.2 : 0.12;
  const line = tint(ink, 0.6);
  const node = tint(primary, wash);
  const group = tint(ink, 0.04);
  const groupBorder = tint(ink, 0.18);
  const series = dark ? SERIES.dark : SERIES.light;
  const paler = series.slice(0, PALETTE_SLOTS - series.length).map((hue) => tint(hue, 0.5));
  const slots = [...series, ...paler];
  const soft = slots.map((hue) => tint(hue, dark ? 0.4 : 0.3));
  const variables = {
    background: surface,
    primaryColor: node,
    mainBkg: node,
    primaryBorderColor: stroke(primary),
    nodeBorder: stroke(primary),
    primaryTextColor: ink,
    textColor: ink,
    nodeTextColor: ink,
    titleColor: ink,
    lineColor: line,
    arrowheadColor: line,
    secondaryColor: tint(secondary, wash),
    secondaryBorderColor: stroke(secondary),
    secondaryTextColor: ink,
    tertiaryColor: group,
    tertiaryBorderColor: groupBorder,
    tertiaryTextColor: ink,
    clusterBkg: group,
    clusterBorder: groupBorder,
    edgeLabelBackground: surface,
    noteBkgColor: tint(warning, 0.18),
    noteBorderColor: tint(warning, 0.7),
    noteTextColor: ink,
    errorBkgColor: tint(error, 0.15),
    errorTextColor: ink,
    dropShadow: 'none',
    strokeWidth: '1.5px',
    // No colour of their own for boxes that stand side by side: Mermaid would
    // give each lane, entity and group a different one.
    borderColorArray: [],
    bkgColorArray: [],
    cScale: soft,
    cScaleLabel: slots.map(() => ink),
    // Twelve series, then the eight fills a journey gives its sections.
    seriesColorArray: [...slots, ...soft.slice(0, 8)],
    plotColorArray: slots,
    git: slots.slice(0, 8),
  };
  // A pie reads its slices from the two palettes emptied above unless they
  // are named one by one.
  slots.forEach((hue, i) => {
    variables[`pie${i + 1}`] = tint(hue, 0.55);
    variables[`pieStroke${i + 1}`] = hue;
  });
  if (font) variables.fontFamily = font;
  return variables;
}

/**
 * Diagram text in, a standalone SVG document out.
 *
 * The colours are written as literal values, not as custom properties of the
 * page: the drawing is shown through an <img>, which no page style reaches.
 * `colors` are the page's own, as `#rrggbb` (the surface the drawing sits on,
 * the ink, and the theme's primary, secondary, warning and error),
 * `font` its font, and `width` the room the drawing has, which a graph
 * tightens itself to fit. Rejects with Mermaid's error when the text is no
 * diagram.
 */
export async function renderDiagram(text, { colors, dark = false, font, width } = {}) {
  const config = {
    theme: dark ? 'dark' : 'default',
    output: { cssVariables: false },
  };
  if (colors) config.themeVariables = themeVariables(colors, dark, font);
  const options = { config };
  if (width > 0 && !KEEPS_ITS_WIDTH.has(mermaid.detectType(text))) options.availableWidth = width;
  const result = await mermaid.render(undefined, text, options);
  return { svg: result.svg, width: result.width, height: result.height };
}
