/**
 * <mermaid-diagram> - a Mermaid code block, drawn.
 *
 * The server writes the element around the code block it would have shown:
 *
 *   <mermaid-diagram>
 *     <pre class="code-block" data-lang="mermaid"><code>flowchart TD ...</code></pre>
 *   </mermaid-diagram>
 *
 * The block is what a reader gets until the drawing is ready, and what stays
 * when the text is no diagram, with the reason under it. A button swaps the
 * drawing for its source and back. Under an ancestor carrying
 * `data-no-diagrams` the block is left alone.
 *
 * The drawing is shown through an <img>, never inlined into the page. Diagram
 * text is untrusted - anyone's message, a bot's reply - and an SVG in an image
 * runs no script and loads nothing, whatever the renderer let through.
 *
 * The renderer is a vendored bundle loaded on the first diagram a page meets.
 * The script tag names it:
 *
 *   <script src="{% static 'ui/js/mermaid_diagram.js' %}"
 *           data-bundle-url="{% static 'ui/js/vendor/mermaid/mermaid-diagram.js' %}"></script>
 */
(function defineMermaidDiagram() {
  const bundleUrl = document.currentScript?.dataset.bundleUrl || '';
  // The card's padding (p-2) on both sides, which the drawing does not get.
  const CARD_PADDING = 16;
  // More than any layout gives: what the container keeps of it is its room.
  const ALL_THE_ROOM = '100000px';
  // A drawing wider than its room shrinks to fit, down to this share of its
  // size: past it the labels are too small to read, and the card scrolls.
  const SMALLEST_SCALE = 0.6;
  // What a drawing takes from the theme, by the name the renderer knows it by.
  const THEME_COLOURS = {
    ink: 'var(--color-base-content)',
    primary: 'var(--color-primary)',
    secondary: 'var(--color-secondary)',
    warning: 'var(--color-warning)',
    error: 'var(--color-error)',
  };

  let bundle = null;
  function loadBundle() {
    if (!bundle) {
      bundle = import(bundleUrl);
      // A failed download is tried again by the next diagram.
      bundle.catch(() => { bundle = null; });
    }
    return bundle;
  }

  function el(tag, className) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    return node;
  }

  let pixel = null;
  // Any colour the browser computed (an oklch(), a color-mix()), as #rrggbb:
  // the renderer does its own sums on colours and reads no other form.
  function hex(colour) {
    pixel = pixel || document.createElement('canvas').getContext('2d', { willReadFrequently: true });
    pixel.clearRect(0, 0, 1, 1);
    // A colour the canvas cannot read leaves the fill as it was: every read
    // starts from the default black, never from the colour read before.
    pixel.save();
    pixel.fillStyle = colour;
    pixel.fillRect(0, 0, 1, 1);
    pixel.restore();
    const [r, g, b] = pixel.getImageData(0, 0, 1, 1).data;
    return '#' + [r, g, b].map((channel) => channel.toString(16).padStart(2, '0')).join('');
  }

  // The colours of the theme around `card`, which a nested [data-theme] may
  // change from the page's: read where the drawing will sit.
  function coloursAround(card) {
    const probe = document.createElement('span');
    probe.hidden = true;
    card.appendChild(probe);
    const colours = { surface: hex(getComputedStyle(card).backgroundColor) };
    for (const [name, value] of Object.entries(THEME_COLOURS)) {
      probe.style.color = value;
      colours[name] = hex(getComputedStyle(probe).color);
    }
    probe.remove();
    return colours;
  }

  const drawn = new Set();

  class MermaidDiagram extends HTMLElement {
    connectedCallback() {
      drawn.add(this);
      // Render once: a re-insertion (an alpine-ajax move) keeps the built tree.
      if (this._built) return;
      this._built = true;
      this._block = this.querySelector('pre');
      this._source = (this._block?.textContent || '').trim();
      // A preview of a few lines (a search result) keeps the text it is.
      if (!this._source || !bundleUrl || this.closest('[data-no-diagrams]')) return;
      // No margin of its own: how far it stands from what surrounds it is the
      // page's to say.
      this.classList.add('not-prose', 'block', 'relative', 'group/diagram');
      this._draw();
    }

    disconnectedCallback() {
      drawn.delete(this);
    }

    // The bubble a message sits in shrinks to what it holds, so its width says
    // nothing before the drawing is in it: ask for everything and read what
    // the container's own limits leave.
    _room() {
      const container = this.parentElement;
      if (!container) return 0;
      this.style.width = ALL_THE_ROOM;
      const room = container.clientWidth;
      this.style.width = '';
      return Math.max(0, room - CARD_PADDING);
    }

    async _draw() {
      const generation = (this._generation = (this._generation || 0) + 1);
      let result;
      try {
        const { renderDiagram } = await loadBundle();
        const card = this._card || this._buildCard();
        const style = getComputedStyle(card);
        result = await renderDiagram(this._source, {
          colors: coloursAround(card),
          dark: style.colorScheme.includes('dark'),
          font: style.fontFamily,
          width: this._room(),
        });
      } catch (error) {
        if (generation === this._generation) this._refuse(error);
        return;
      }
      // A theme switched while this one was drawing: the later call wins.
      if (generation !== this._generation) return;
      this._image.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(result.svg);
      this._image.width = Math.round(result.width);
      this._image.height = Math.round(result.height);
      this._image.style.minWidth = Math.round(result.width * SMALLEST_SCALE) + 'px';
      this._show(this._showsSource ? 'source' : 'drawing');
    }

    _buildCard() {
      this._card = el('div', 'rounded-lg border border-base-content/10 bg-base-100 p-2 overflow-x-auto');
      this._image = el('img', 'block mx-auto max-w-full h-auto');
      this._image.alt = gettext('Diagram');
      this._image.decoding = 'async';
      this._card.appendChild(this._image);
      this._card.hidden = true;

      this._toggle = el('button', 'btn btn-xs btn-square absolute top-1 right-1 bg-base-100/80 hover:bg-base-100 border-base-300 shadow-xs opacity-0 group-hover/diagram:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100 transition-opacity');
      this._toggle.type = 'button';
      this._toggle.hidden = true;
      this._toggle.addEventListener('click', () => {
        this._showsSource = !this._showsSource;
        this._show(this._showsSource ? 'source' : 'drawing');
      });

      this.prepend(this._card);
      this.appendChild(this._toggle);
      return this._card;
    }

    _show(view) {
      const source = view === 'source';
      if (this._reason) {
        this._reason.remove();
        this._reason = null;
      }
      this._card.hidden = source;
      this._block.hidden = !source;
      this._toggle.hidden = false;
      this.setAttribute('data-drawn', '');
      const label = source ? gettext('Show the diagram') : gettext('Show the source');
      this._toggle.title = label;
      this._toggle.setAttribute('aria-label', label);
      const icon = el('i', 'w-3 h-3');
      icon.setAttribute('data-lucide', source ? 'workflow' : 'code');
      this._toggle.replaceChildren(icon);
      if (window.LucideUtils) window.LucideUtils.draw(this._toggle);
    }

    // The text is no diagram: it stays a code block, and says why.
    _refuse(error) {
      if (this._card) this._card.hidden = true;
      if (this._toggle) this._toggle.hidden = true;
      this._block.hidden = false;
      this.removeAttribute('data-drawn');
      if (!this._reason) {
        // The words in the ink of the page, which reads on any bubble; only
        // the icon wears the colour of an error.
        this._reason = el('p', 'flex items-start gap-1 mt-1 text-xs text-base-content/70');
        this.appendChild(this._reason);
      }
      // Mermaid words what is wrong with the text (a line, a column); a
      // download that failed has no words worth showing.
      const detail = error && error.code ? String(error.message || '').split('\n')[0] : '';
      const icon = el('i', 'w-3.5 h-3.5 shrink-0 mt-px text-error');
      icon.setAttribute('data-lucide', 'triangle-alert');
      const words = el('span');
      words.textContent = detail
        ? interpolate(gettext('This diagram could not be drawn: %(reason)s'), { reason: detail }, true)
        : gettext('This diagram could not be drawn.');
      this._reason.replaceChildren(icon, words);
      if (window.LucideUtils) window.LucideUtils.draw(this._reason);
    }
  }

  if (!customElements.get('mermaid-diagram')) {
    customElements.define('mermaid-diagram', MermaidDiagram);
  }

  // A drawing carries the colours of the theme it was drawn under.
  new MutationObserver(() => {
    for (const diagram of drawn) {
      if (diagram._card) diagram._draw();
    }
  }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
})();
