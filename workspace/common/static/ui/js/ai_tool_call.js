/**
 * <ai-tool-call> - one tool a bot ran, or is running: a summary line (icon,
 * label, the argument that tells which call this was) that opens on the
 * arguments and the result.
 *
 * One implementation for both rendering paths. The timeline of a finished
 * reply writes the element from Django (_tool_call_row.html); the steps of a
 * reply under way bind it from the events (conversation_pane.html), which
 * name a call by its tool and its arguments alone:
 *
 *   <ai-tool-call icon="🌤" label="Checked the weather" detail-key="location"
 *     arguments='{"location": "Lyon"}' result="12 °C"></ai-tool-call>
 *
 * Attributes:
 *   - icon           the tool's emoji.
 *   - label          past tense, for a call that is over.
 *   - running-label  present participle, shown while `running` is set.
 *   - detail-key     the argument shown beside the label.
 *   - arguments      what the model called the tool with, as it wrote it:
 *                    the JSON text of an object, shown as it stands when it
 *                    is not one.
 *   - result         what the tool answered; nothing while it runs.
 *   - running        boolean attribute - the call is still in flight.
 *   - error          boolean attribute - the call failed.
 *
 * Every attribute may change after the element is in the page: Alpine binds
 * them once the node is inserted, and `running` goes when the call ends. The
 * row is redrawn in place, so one the reader opened stays open.
 */

// What a page shows of a call it is only told the tool and the arguments of:
// the tool's badge, from the catalogue the page embeds
// (#ai-tool-badges-data), in the shape the element takes.
window.aiToolCall = (function aiToolCallHelpers() {
  const UNKNOWN_ICON = '⚡';
  let badges = null;

  function catalogue() {
    if (badges) return badges;
    badges = {};
    try {
      const embedded = document.getElementById('ai-tool-badges-data');
      if (embedded) badges = JSON.parse(embedded.textContent) || {};
    } catch (e) {
      // Calls then show under the name of their tool.
    }
    return badges;
  }

  // A tool the catalogue does not know (registered since the page loaded)
  // shows under its own name.
  function attributesFor(tool, argumentsText) {
    const badge = catalogue()[tool] || {};
    return {
      icon: badge.icon || UNKNOWN_ICON,
      label: badge.label || tool,
      runningLabel: badge.running_label || badge.label || tool,
      askedLabel: badge.asked_label || badge.label || tool,
      detailKey: badge.detail_key || '',
      arguments: argumentsText || '',
    };
  }

  // A number a double cannot hold (an identifier past 2^53) keeps the
  // digits it was written with: shown rounded, it would name something else.
  function keepDigits(key, value, context) {
    const written = context && context.source;
    if (typeof value !== 'number' || written === undefined || String(value) === written) return value;
    return JSON.rawJSON(written);
  }

  // Whether this browser hands a reviver the text of each value and can
  // put it back as it was written (Chrome 114, Firefox 135, Safari 18.4).
  function keepsDigits() {
    let handed = false;
    try {
      JSON.parse('1', (key, value, context) => {
        handed = Boolean(context && context.source === '1');
        return value;
      });
    } catch (e) {
      return false;
    }
    return handed && typeof JSON.rawJSON === 'function';
  }

  const exact = keepsDigits();

  // The strings and the numbers of a JSON text, in turn: a string is
  // matched whole, so that digits inside one are not taken for a number.
  const JSON_SCALARS = /"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;

  // The most digits a double is sure to hold, whatever the number.
  const SURE_DIGITS = 15;

  // Whether the text holds a number a double may not hold as written. An
  // integer is judged exactly. Any other form (a fraction, an exponent) by
  // its digits: a number called lossy by excess only shows as it was written.
  function roundsANumber(text) {
    return (text.match(JSON_SCALARS) || []).some((token) => {
      if (token[0] === '"') return false;
      if (/^-?\d+$/.test(token)) return !Number.isSafeInteger(Number(token));
      const digits = token.replace(/[eE].*$/, '').replace(/[-.]/g, '').replace(/^0+/, '');
      // Out of a double's range as well: read, it would be no number at
      // all, or nothing where the text names a quantity.
      const value = Number(token);
      const vanished = value === 0 && digits.length > 0;
      return digits.length > SURE_DIGITS || !Number.isFinite(value) || vanished;
    });
  }

  // The arguments as an object, null when the text is not the JSON of one.
  // Where a browser cannot keep the digits of a number it would round, the
  // arguments are null too: the row then shows them as they stand.
  function parseArguments(text) {
    if (!text) return {};
    if (!exact && roundsANumber(text)) return null;
    try {
      const parsed = exact ? JSON.parse(text, keepDigits) : JSON.parse(text);
      return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : null;
    } catch (e) {
      return null;
    }
  }

  function asText(value) {
    return typeof value === 'string' ? value : JSON.stringify(value);
  }

  // The one argument that tells a reader which call this was. A list is
  // read out: the line is short, and its repr would fill it with brackets.
  function detailOf(parsed, key) {
    if (!parsed || !key || parsed[key] == null) return '';
    const value = parsed[key];
    return Array.isArray(value) ? value.map(asText).join(', ') : asText(value);
  }

  return { attributesFor, parseArguments, asText, detailOf };
})();

(function defineAiToolCall() {
  if (typeof HTMLElement === 'undefined' || typeof customElements === 'undefined') return;

  const OBSERVED = ['icon', 'label', 'running-label', 'detail-key', 'arguments', 'result', 'running', 'error'];
  const { parseArguments, asText, detailOf } = window.aiToolCall;

  function make(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
  }

  class AiToolCall extends HTMLElement {
    static get observedAttributes() {
      return OBSERVED;
    }

    connectedCallback() {
      // Built once: a re-insertion (reparenting, an alpine-ajax move) keeps
      // the tree, and with it a row the reader opened.
      if (!this._parts) this._build();
      this._draw();
    }

    attributeChangedCallback() {
      if (this._parts) this._draw();
    }

    _build() {
      this.classList.add('block', 'min-w-0');
      const summary = make(
        'summary',
        'flex items-center gap-1 cursor-pointer list-none select-none min-w-0 hover:text-base-content/60 transition-colors',
      );
      const icon = make('span', 'shrink-0');
      const label = make('span', 'shrink-0');
      const detail = make('span', 'truncate min-w-0 opacity-80');
      const chevron = make('i', 'w-3 h-3 shrink-0 transition-transform group-open/call:rotate-180');
      chevron.setAttribute('data-lucide', 'chevron-down');
      summary.append(icon, label, detail, chevron);

      const body = make('div', 'mt-1 mb-1.5 ml-5 flex flex-col gap-1 min-w-0');
      const details = make('details', 'group/call min-w-0');
      details.append(summary, body);
      this._parts = { summary, icon, label, detail, body };
      this.replaceChildren(details);

      // Belt and braces with the page's icon observer: a row inside an
      // Alpine x-for clone must not depend on the observer having seen it.
      // Through LucideUtils, which clones one svg per icon name:
      // lucide.createIcons() goes over its whole icon set on every call.
      if (typeof lucide !== 'undefined' && window.LucideUtils) window.LucideUtils.draw(this);
    }

    _draw() {
      const { summary, icon, label, detail, body } = this._parts;
      const text = (name) => this.getAttribute(name) || '';
      const failed = this.hasAttribute('error');
      const parsed = parseArguments(text('arguments'));

      summary.classList.toggle('text-error/70', failed);
      icon.textContent = text('icon');
      label.textContent = (this.hasAttribute('running') && text('running-label')) || text('label');
      detail.textContent = detailOf(parsed, text('detail-key'));
      detail.hidden = !detail.textContent;

      const blocks = [];
      if (parsed === null) {
        blocks.push(make('pre', 'whitespace-pre-wrap wrap-break-word font-mono text-[0.7rem]', text('arguments')));
      } else if (Object.keys(parsed).length) {
        const list = make('div', 'flex flex-col gap-0.5');
        for (const [key, value] of Object.entries(parsed)) {
          const row = make('div', 'wrap-break-word');
          row.append(make('span', 'font-medium', key), `: ${asText(value)}`);
          list.append(row);
        }
        blocks.push(list);
      }
      if (text('result')) {
        const result = make(
          'pre',
          'max-h-60 overflow-y-auto whitespace-pre-wrap wrap-break-word rounded-lg bg-base-300/40 p-2 font-mono text-[0.7rem]',
          text('result'),
        );
        result.classList.toggle('text-error', failed);
        blocks.push(result);
      }
      body.replaceChildren(...blocks);
    }
  }

  if (!customElements.get('ai-tool-call')) {
    customElements.define('ai-tool-call', AiToolCall);
  }
})();
