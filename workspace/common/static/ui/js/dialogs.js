// Promise-based replacements for window.alert / window.confirm / window.prompt.
// Uses the <dialog> partials defined in workspace/common/templates/ui/partials/dialogs.html.
const AppDialog = {
  _setIcon(iconEl, icon, iconClass) {
    while (iconEl.firstChild) iconEl.removeChild(iconEl.firstChild);
    if (icon) {
      const i = document.createElement('i');
      i.setAttribute('data-lucide', icon);
      i.className = 'w-5 h-5';
      iconEl.appendChild(i);
      iconEl.className = `shrink-0 w-10 h-10 rounded-lg flex items-center justify-center ${iconClass || 'bg-base-200 text-base-content'}`;
    } else {
      iconEl.className = 'hidden';
    }
  },

  // `signal` withdraws the question: aborting it closes the dialog and answers no.
  confirm({ title = gettext('Confirm'), message = pgettext('confirm dialog', 'Are you sure?'), okLabel = gettext('OK'), cancelLabel = gettext('Cancel'), okClass = 'btn-primary', icon = '', iconClass = '', signal = null } = {}) {
    return new Promise((resolve) => {
      const dialog = document.getElementById('app-dialog-confirm');
      const iconEl = document.getElementById('app-dialog-confirm-icon');
      const titleEl = document.getElementById('app-dialog-confirm-title');
      const messageEl = document.getElementById('app-dialog-confirm-message');
      const okBtn = document.getElementById('app-dialog-confirm-ok');
      const cancelBtn = document.getElementById('app-dialog-confirm-cancel');

      this._setIcon(iconEl, icon, iconClass);
      titleEl.textContent = title;
      messageEl.textContent = message;
      okBtn.textContent = okLabel;
      cancelBtn.textContent = cancelLabel;
      okBtn.className = `btn btn-sm ${okClass}`;

      const cleanup = () => {
        okBtn.removeEventListener('click', onOk);
        dialog.removeEventListener('close', onClose);
        dialog.removeEventListener('keydown', onKeydown);
        signal?.removeEventListener('abort', onAbort);
      };

      const onOk = () => {
        cleanup();
        dialog.close();
        resolve(true);
      };

      const onClose = () => {
        cleanup();
        resolve(false);
      };

      const onAbort = () => {
        cleanup();
        dialog.close();
        resolve(false);
      };

      const onKeydown = (e) => {
        // Enter on a focused button other than OK (Cancel, the header's
        // close) must do what that button does: leave it to the button.
        const onOtherButton = e.target !== okBtn && !!e.target.closest('button');
        if (e.key === 'Enter' && !onOtherButton) {
          e.preventDefault();
          e.stopPropagation();
          onOk();
        }
      };

      okBtn.addEventListener('click', onOk);
      dialog.addEventListener('close', onClose);
      dialog.addEventListener('keydown', onKeydown);
      signal?.addEventListener('abort', onAbort);
      dialog.showModal();
      okBtn.focus();
    });
  },

  prompt({ title = gettext('Input'), message = '', value = '', placeholder = '', okLabel = gettext('OK'), cancelLabel = gettext('Cancel'), okClass = 'btn-primary', icon = '', iconClass = '', inputSize = 'md' } = {}) {
    return new Promise((resolve) => {
      const dialog = document.getElementById('app-dialog-prompt');
      const iconEl = document.getElementById('app-dialog-prompt-icon');
      const titleEl = document.getElementById('app-dialog-prompt-title');
      const messageEl = document.getElementById('app-dialog-prompt-message');
      const input = document.getElementById('app-dialog-prompt-input');
      const textarea = document.getElementById('app-dialog-prompt-textarea');
      const okBtn = document.getElementById('app-dialog-prompt-ok');
      const cancelBtn = document.getElementById('app-dialog-prompt-cancel');

      this._setIcon(iconEl, icon, iconClass);
      titleEl.textContent = title;
      messageEl.textContent = message;
      messageEl.style.display = message ? '' : 'none';

      const useTextarea = inputSize === 'textarea';
      const activeInput = useTextarea ? textarea : input;
      const hiddenInput = useTextarea ? input : textarea;

      activeInput.classList.remove('hidden');
      hiddenInput.classList.add('hidden');

      activeInput.value = value;
      activeInput.placeholder = placeholder;

      if (!useTextarea) {
        input.className = `input w-full mt-4 ${inputSize === 'sm' ? 'input-sm' : ''}`;
      }

      okBtn.textContent = okLabel;
      cancelBtn.textContent = cancelLabel;
      okBtn.className = `btn btn-sm ${okClass}`;

      const cleanup = () => {
        okBtn.removeEventListener('click', onOk);
        dialog.removeEventListener('close', onClose);
        activeInput.removeEventListener('keydown', onKeydown);
      };

      const onOk = () => {
        cleanup();
        const val = activeInput.value;
        dialog.close();
        resolve(val);
      };

      const onClose = () => {
        cleanup();
        resolve(null);
      };

      const onKeydown = (e) => {
        if (e.key === 'Enter' && !useTextarea) {
          e.preventDefault();
          e.stopPropagation();
          onOk();
        }
      };

      okBtn.addEventListener('click', onOk);
      dialog.addEventListener('close', onClose);
      activeInput.addEventListener('keydown', onKeydown);
      dialog.showModal();
      activeInput.focus();
      activeInput.select();
    });
  },

  // `html` is shown in place of `message`: markup the server rendered and
  // escaped, never text from a person or a model.
  message({ title = gettext('Message'), message = gettext('Done.'), html = '', okLabel = gettext('OK'), icon = '', iconClass = '' } = {}) {
    return new Promise((resolve) => {
      const dialog = document.getElementById('app-dialog-message');
      const iconEl = document.getElementById('app-dialog-message-icon');
      const titleEl = document.getElementById('app-dialog-message-title');
      const messageEl = document.getElementById('app-dialog-message-message');
      const okBtn = document.getElementById('app-dialog-message-ok');

      this._setIcon(iconEl, icon, iconClass);
      titleEl.textContent = title;
      if (html) messageEl.innerHTML = html;
      else messageEl.textContent = message;
      // Rendered blocks carry their own spacing.
      messageEl.classList.toggle('whitespace-pre-line', !html);
      okBtn.textContent = okLabel;

      const onClose = () => {
        dialog.removeEventListener('close', onClose);
        messageEl.textContent = '';
        resolve();
      };

      dialog.addEventListener('close', onClose);
      dialog.showModal();
    });
  },

  error({ title = gettext('Error'), message = gettext('An error occurred.'), okLabel = gettext('OK') } = {}) {
    return this.message({ title, message, okLabel, icon: 'circle-alert', iconClass: 'bg-error/10 text-error' });
  },

  // With a `checkbox` label, resolves { value, checked } instead of the bare value.
  select({ title = gettext('Select'), message = '', options = [], value = '', okLabel = gettext('OK'), cancelLabel = gettext('Cancel'), okClass = 'btn-primary', icon = '', iconClass = '', checkbox = '' } = {}) {
    return new Promise((resolve) => {
      const dialog = document.getElementById('app-dialog-select');
      const iconEl = document.getElementById('app-dialog-select-icon');
      const titleEl = document.getElementById('app-dialog-select-title');
      const messageEl = document.getElementById('app-dialog-select-message');
      const select = document.getElementById('app-dialog-select-input');
      const checkboxRow = document.getElementById('app-dialog-select-checkbox-row');
      const checkboxInput = document.getElementById('app-dialog-select-checkbox');
      const checkboxLabel = document.getElementById('app-dialog-select-checkbox-label');
      const okBtn = document.getElementById('app-dialog-select-ok');
      const cancelBtn = document.getElementById('app-dialog-select-cancel');

      this._setIcon(iconEl, icon, iconClass);
      titleEl.textContent = title;
      messageEl.textContent = message;
      messageEl.style.display = message ? '' : 'none';
      checkboxRow.classList.toggle('hidden', !checkbox);
      checkboxRow.classList.toggle('flex', !!checkbox);
      checkboxLabel.textContent = checkbox;
      checkboxInput.checked = false;

      while (select.firstChild) select.removeChild(select.firstChild);
      for (const opt of options) {
        const o = document.createElement('option');
        o.value = opt.value !== undefined ? opt.value : opt.label;
        o.textContent = opt.label || opt.value;
        if (o.value === value) o.selected = true;
        select.appendChild(o);
      }

      okBtn.textContent = okLabel;
      cancelBtn.textContent = cancelLabel;
      okBtn.className = `btn btn-sm ${okClass}`;

      const cleanup = () => {
        okBtn.removeEventListener('click', onOk);
        dialog.removeEventListener('close', onClose);
      };

      const onOk = () => {
        cleanup();
        const val = select.value;
        dialog.close();
        resolve(checkbox ? { value: val, checked: checkboxInput.checked } : val);
      };

      const onClose = () => {
        cleanup();
        resolve(checkbox ? { value: null, checked: false } : null);
      };

      okBtn.addEventListener('click', onOk);
      dialog.addEventListener('close', onClose);
      dialog.showModal();
      select.focus();
    });
  },

  // personalOnly leaves out the group spaces and My Files itself, which is no folder.
  folderPicker({ title, message, okLabel, cancelLabel, okClass, icon, iconClass, personalOnly } = {}) {
    return new Promise((resolve) => {
      window.dispatchEvent(new CustomEvent('picker:open', {
        detail: {
          options: { mode: 'folder', title, message, okLabel, cancelLabel, okClass, icon, iconClass, personalOnly },
          resolve,
        },
      }));
    });
  },

  filePicker({ title, message, okLabel, cancelLabel, okClass, icon, iconClass, multiple } = {}) {
    return new Promise((resolve) => {
      window.dispatchEvent(new CustomEvent('picker:open', {
        detail: {
          options: { mode: 'file', title, message, okLabel, cancelLabel, okClass, icon, iconClass, multiple },
          resolve,
        },
      }));
    });
  }
};
