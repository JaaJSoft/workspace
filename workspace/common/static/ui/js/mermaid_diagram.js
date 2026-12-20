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
 * A drawing is laid out for the room its parent can give, which it learns by
 * asking for more than any layout has: the parent must have a width of its
 * own or a maximum one, or the drawing is never tightened to fit.
 *
 * The renderer is a vendored bundle loaded on the first diagram a page meets.
 * The script tag names it:
 *
 *   <script src="{% static 'ui/js/mermaid_diagram.js' %}"
 *           data-bundle-url="{% static 'ui/js/vendor/mermaid/mermaid-diagram.js' %}"></script>
 */
(function defineMermaidDiagram() {
  const bundleUrl = document.currentScript?.dataset.bundleUrl || '';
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
  const FRAME_SIDES = ['paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth'];

  const connected = new Set();
  // The diagrams left as code because the renderer did not download.
  const unloaded = new Set();
  let bundle = null;
  let failedDownloads = 0;
  let sources = 0;

  function loadBundle() {
    if (!bundle) {
      // A browser may keep the failed download of a module for the life of
      // the page and answer its address from it: a retry asks under another.
      const retry = failedDownloads ? `${bundleUrl.includes('?') ? '&' : '?'}retry=${failedDownloads}` : '';
      bundle = import(bundleUrl + retry);
      bundle.then(
        () => {
          const waiting = [...unloaded];
          unloaded.clear();
          for (const diagram of waiting) {
            if (diagram.isConnected) diagram._draw();
          }
        },
        () => {
          bundle = null;
          failedDownloads += 1;
        },
      );
    }
    return bundle;
  }

  function el(tag, className) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    return node;
  }

  // Any colour of the page (an oklch(), a var()) as #rrggbb, the one form the
  // renderer does its sums on, or null when the browser cannot say. Mixed in
  // sRGB with nothing, a colour is written back as `color(srgb r g b)`, each
  // channel from 0 to 1 and a little past for a colour sRGB cannot hold.
  // Never read off a canvas: a browser guarding against fingerprinting hands
  // back other pixels than the ones painted.
  function hex(probe, colour) {
    probe.style.color = '';
    probe.style.color = `color-mix(in srgb, ${colour} 100%, transparent)`;
    const channels = getComputedStyle(probe).color.match(/^color\(srgb ([^ )]+) ([^ )]+) ([^ )/]+)/);
    if (!channels) return null;
    return '#' + channels.slice(1).map((channel) => {
      const share = Math.min(1, Math.max(0, Number.parseFloat(channel) || 0));
      return Math.round(share * 255).toString(16).padStart(2, '0');
    }).join('');
  }

  // The colours of the theme around `card`, which a nested [data-theme] may
  // change from the page's: read where the drawing will sit. Undefined when
  // one of them cannot be read, and the renderer then keeps its own.
  function coloursAround(card) {
    const probe = document.createElement('span');
    probe.hidden = true;
    card.appendChild(probe);
    const colours = { surface: hex(probe, getComputedStyle(card).backgroundColor) };
    for (const [name, value] of Object.entries(THEME_COLOURS)) colours[name] = hex(probe, value);
    probe.remove();
    return Object.values(colours).every(Boolean) ? colours : undefined;
  }

  class MermaidDiagram extends HTMLElement {
    connectedCallback() {
      connected.add(this);
      // Render once: a re-insertion (an alpine-ajax move) keeps the built tree.
      if (this._built) return;
      const block = this.querySelector('pre');
      // The parser connects an element it meets in the page's own markup
      // before it has read what the element holds: the block comes later.
      if (!block && document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => {
          if (this.isConnected) this.connectedCallback();
        }, { once: true });
        return;
      }
      this._built = true;
      this._block = block;
      this._source = (block?.textContent || '').trim();
      // A preview of a few lines (a search result) keeps the text it is.
      if (!this._source || !bundleUrl || this.closest('[data-no-diagrams]')) return;
      this._draws = true;
      // What a reader who cannot see the drawing is read in its place.
      if (!block.id) {
        sources += 1;
        block.id = `mermaid-source-${sources}`;
      }
      // No margin of its own: how far it stands from what surrounds it is the
      // page's to say.
      this.classList.add('not-prose', 'block', 'relative', 'group/diagram');
      this._draw();
    }

    disconnectedCallback() {
      connected.delete(this);
    }

    // The bubble a message sits in shrinks to what it holds, so its width says
    // nothing before the drawing is in it: ask for everything and read what
    // the container's own limits leave, less the frame of the card.
    _room() {
      const container = this.parentElement;
      if (!container) return 0;
      this.style.width = ALL_THE_ROOM;
      const room = container.clientWidth;
      this.style.width = '';
      const card = getComputedStyle(this._card);
      const frame = FRAME_SIDES.reduce((sum, side) => sum + (Number.parseFloat(card[side]) || 0), 0);
      return Math.max(0, room - frame);
    }

    async _draw() {
      const generation = (this._generation = (this._generation || 0) + 1);
      let renderDiagram;
      try {
        ({ renderDiagram } = await loadBundle());
      } catch {
        if (generation === this._generation) {
          unloaded.add(this);
          this._refuse(null);
        }
        return;
      }
      let result;
      try {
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
      // A description is read from its element even while that one is hidden.
      this._image.setAttribute('aria-describedby', this._block.id);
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

    // It stays a code block, and says why: `error` is the renderer's when the
    // text is no diagram, and null when the renderer itself did not download.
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
      // Mermaid words what is wrong with the text (a line, a column).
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
    for (const diagram of connected) {
      if (diagram._draws) diagram._draw();
    }
  }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
})();
