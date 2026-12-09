// The blur of sensitive previews (files/sensitivity.py): one setting for the
// whole of Workspace, set from the Preferences panel of any module that shows
// previews (files/ui/partials/sensitive_blur_prefs.html). Every copy of the
// panel on a page reads the one `sensitiveBlur` store, so the popover and the
// mobile dialog never disagree.
//
// The page root carries what the blur hangs on (scripts/frontend/input.css):
// `data-blur-sensitive`, the lowest level blurred, and the two softenings.
// base.html renders them; the store moves them at once, before the save.

// Each option's setting key and the page root attribute it flips.
const SENSITIVE_BLUR_REVEALS = {
  reveal_on_hover: ['reveal_sensitive_on_hover', 'data-reveal-sensitive-on-hover'],
  reveal_in_viewer: ['reveal_sensitive_in_viewer', 'data-reveal-sensitive-in-viewer'],
};

// `initial` is what sensitive_blur_settings rendered: the preference, its two
// softenings and the slider's steps, strictest first, the last one off.
// `settled(key, value)` hears the value an option ends on once its latest
// write is answered: the one saved, or the one put back on a refusal.
window.createSensitiveBlur = function createSensitiveBlur({ initial, root, save, notifyError, settled = () => {} }) {
  return {
    value: initial.value,
    reveal_on_hover: !!initial.reveal_on_hover,
    reveal_in_viewer: !!initial.reveal_in_viewer,
    choices: Array.isArray(initial.choices) ? initial.choices : [],
    // The step under the thumb while the slider is dragged.
    draft: null,
    _versions: {},
    // Per option: the value the server last accepted, and the tail of its
    // queue of writes.
    _saved: {
      value: initial.value,
      reveal_on_hover: !!initial.reveal_on_hover,
      reveal_in_viewer: !!initial.reveal_in_viewer,
    },
    _writes: {},

    isOff() {
      return this.value === 'off';
    },

    // The slider's step: the one under the thumb while it is dragged, the
    // saved preference otherwise.
    step() {
      if (this.draft !== null) return this.draft;
      return Math.max(this.choices.findIndex((choice) => choice.value === this.value), 0);
    },

    label() {
      const choice = this.choices[this.step()];
      return choice ? choice.label : '';
    },

    // While the thumb moves: the page blurs as that step would, nothing is
    // saved. The preference itself stays put, so a refused save still has
    // the previous value to put back.
    preview(step) {
      const choice = this.choices[step];
      if (!choice) return;
      this.draft = step;
      this._applyBlur(choice.value);
    },

    // Once the thumb is released: one save, or the saved step back on the
    // page when the thumb ended where it started.
    commit(step) {
      this.draft = null;
      const choice = this.choices[step];
      if (!choice || choice.value === this.value) {
        this._applyBlur(this.value);
        return Promise.resolve();
      }
      return this._save('value', 'sensitive_blur', choice.value, (v) => this._showBlur(v));
    },

    setReveal(option, enabled) {
      const [key, attribute] = SENSITIVE_BLUR_REVEALS[option];
      return this._save(option, key, !!enabled, (v) => root.toggleAttribute(attribute, v));
    },

    // Applied at once, written in the background. The writes of one option
    // go out one at a time, and a change made while one is in flight
    // replaces whatever was waiting behind it: nothing orders two requests
    // on the server, so the last value chosen could otherwise be stored
    // before an older one. When the latest write is refused, the option
    // goes back to the last value the server accepted.
    _save(field, key, value, apply) {
      const version = (this._versions[field] || 0) + 1;
      this._versions[field] = version;
      this[field] = value;
      apply(value);
      const isLatest = () => this._versions[field] === version;
      const write = () => {
        if (!isLatest()) return undefined;
        return save(key, value).then(
          () => {
            this._saved[field] = value;
            if (isLatest()) settled(key, value);
          },
          () => {
            if (!isLatest()) return;
            this[field] = this._saved[field];
            apply(this[field]);
            notifyError();
            settled(key, this[field]);
          },
        );
      };
      this._writes[field] = (this._writes[field] || Promise.resolve()).then(write);
      return this._writes[field];
    },

    // What the page shows for a blur value: the step under the thumb while
    // the slider is dragged, so a write settling meanwhile leaves the
    // preview alone.
    _showBlur(value) {
      this._applyBlur(this.draft === null ? value : this.choices[this.draft].value);
    },

    // Its value is the lowest level the preference blurs, its step + 1; the
    // last step, off, blurs nothing and drops it.
    _applyBlur(value) {
      const step = this.choices.findIndex((choice) => choice.value === value);
      if (step < 0 || step === this.choices.length - 1) {
        root.removeAttribute('data-blur-sensitive');
      } else {
        root.setAttribute('data-blur-sensitive', String(step + 1));
      }
    },
  };
};

document.addEventListener('alpine:init', () => {
  const el = document.getElementById('sensitive-blur-data');
  let initial = null;
  try {
    initial = el ? JSON.parse(el.textContent) : null;
  } catch (_) {
    // Unreadable: the panel shows no blur preferences.
  }
  if (!initial) return;
  Alpine.store('sensitiveBlur', window.createSensitiveBlur({
    initial,
    root: document.documentElement,
    save: (key, value) => window.saveUserSetting('core', key, value),
    notifyError: () => window.AppAlert.error(gettext('Could not save the preference')),
    // A page that lists by the preference (Photos' Hide preference) lists
    // again from the value the server holds, saved or put back.
    settled: (key, value) => {
      window.dispatchEvent(new CustomEvent('sensitive-blur-settled', { detail: { key, value } }));
    },
  }));
});
