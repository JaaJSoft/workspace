/**
 * Shared icon picker Alpine.js component.
 *
 * Usage:
 *   x-data="iconPicker(uuid, initialIcon, initialColor, apiEndpoint, onSaved)"
 *
 * @param {string} uuid        - The entity UUID
 * @param {string} initialIcon - Current icon name (default: 'folder')
 * @param {string} initialColor- Current color class (default: 'text-warning')
 * @param {string} apiEndpoint - PATCH endpoint, e.g. '/api/v1/files/' or '/api/v1/mail/folders/'
 * @param {function} onSaved   - Optional callback(icon, color, uuid) after successful save
 */
window.ICON_PICKER_ICONS = [
  'folder', 'folder-open', 'briefcase', 'archive', 'box',
  'book', 'bookmark', 'heart', 'star', 'flag',
  'home', 'building', 'camera', 'music', 'video',
  'image', 'file-text', 'code', 'database', 'server',
  'cloud', 'download', 'upload', 'settings', 'wrench',
  'lock', 'unlock', 'shield', 'key', 'user',
  'users', 'mail', 'send', 'inbox', 'calendar',
  'clock', 'zap', 'rocket', 'gift', 'shopping-bag',
  'circle-dollar-sign', 'credit-card', 'gamepad-2', 'graduation-cap', 'trophy',
  'tag', 'alert-triangle', 'check-circle', 'info', 'newspaper',
  'bell', 'flame', 'eye', 'bug', 'sparkles',
  'lightbulb', 'megaphone', 'message-circle', 'phone',
];

window.ICON_PICKER_COLORS = [
  { name: gettext('Yellow'), class: 'text-warning' },
  { name: gettext('Blue'), class: 'text-info' },
  { name: gettext('Green'), class: 'text-success' },
  { name: gettext('Red'), class: 'text-error' },
  { name: gettext('Purple'), class: 'text-secondary' },
  { name: gettext('Pink'), class: 'text-pink-500' },
  { name: gettext('Orange'), class: 'text-orange-500' },
  { name: gettext('Cyan'), class: 'text-cyan-500' },
  { name: gettext('Gray'), class: 'text-base-content/60' },
];

window.iconPicker = function iconPicker(uuid, initialIcon, initialColor, apiEndpoint, onSaved) {
  return {
    uuid: uuid,
    selectedIcon: initialIcon || 'folder',
    selectedColor: initialColor || 'text-warning',
    saving: false,
    saved: false,
    saveTimeout: null,
    // The choice the timer will send: {uuid, icon, color}.
    _pendingSave: null,

    init() {},

    icons: window.ICON_PICKER_ICONS,

    colors: window.ICON_PICKER_COLORS,

    selectIcon(icon) {
      this.selectedIcon = icon;
      this.save();
      this.updatePreviewIcon();
    },

    selectColor(color) {
      this.selectedColor = color;
      this.save();
      this.updatePreviewIcon();
    },

    updatePreviewIcon() {
      const container = this.$refs.previewIcon;
      if (!container) return;

      while (container.firstChild) {
        container.removeChild(container.firstChild);
      }

      const icon = document.createElement('i');
      icon.setAttribute('data-lucide', this.selectedIcon);
      icon.className = 'w-8 h-8 ' + this.selectedColor;
      container.appendChild(icon);

    },

    // A choice is sent 300 ms after the last one, for the item it was made
    // on: a picker that moved to another item in the meantime (a dialog
    // reopened on another folder) sends it there, not to the new one.
    save() {
      const target = { uuid: this.uuid, icon: this.selectedIcon, color: this.selectedColor };
      if (this.saveTimeout) {
        clearTimeout(this.saveTimeout);
        if (this._pendingSave && this._pendingSave.uuid !== target.uuid) this._send(this._pendingSave);
      }
      this.saved = false;
      this._pendingSave = target;
      this.saveTimeout = setTimeout(() => {
        this.saveTimeout = null;
        this._pendingSave = null;
        this._send(target);
      }, 300);
    },

    async _send(target) {
      this.saving = true;
      try {
        const response = await fetch(`${apiEndpoint}${target.uuid}`, {
          method: 'PATCH',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': getCSRFToken()
          },
          body: JSON.stringify({ icon: target.icon, color: target.color })
        });

        if (response.ok) {
          this.saved = true;
          if (typeof onSaved === 'function') {
            onSaved(target.icon, target.color, target.uuid);
          }
          setTimeout(() => { this.saved = false; }, 2000);
        }
      } catch (error) {
        console.error('Failed to save icon:', error);
      } finally {
        this.saving = false;
      }
    },

  };
};
