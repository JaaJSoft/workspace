// The dialog the "Change icon" action opens on a folder
// (folder_icon_dialog.html): the shared icon picker (ui/js/icon_picker.js),
// saving each choice as it is made. A listing row does not carry the
// folder's icon and color, so the folder is read before the dialog opens.
window.folderIconDialog = function folderIconDialog() {
  // The group folders opened here: a save may land after the dialog moved
  // to another folder, so it is told apart by its uuid.
  const groupFolders = new Set();
  const picker = window.iconPicker('', 'folder', 'text-warning', '/api/v1/files/', (icon, color, uuid) => {
    window.dispatchEvent(new CustomEvent('pinned-folders-changed'));
    window.dispatchEvent(new CustomEvent('folder-icons-changed'));
    if (groupFolders.has(uuid)) window.dispatchEvent(new CustomEvent('group-folders-changed'));
  });

  return {
    ...picker,
    name: '',
    _openSeq: 0,

    async openFor(detail) {
      const seq = ++this._openSeq;
      let response = null;
      try {
        response = await fetch(`/api/v1/files/${encodeURIComponent(detail.uuid)}`, {
          headers: { Accept: 'application/json' },
        });
      } catch (_) {}
      if (seq !== this._openSeq) return;
      if (!response || !response.ok) {
        window.AppAlert.error(await window.apiErrorFrom(response, gettext('Could not open this folder.')));
        return;
      }
      const folder = await response.json();
      if (seq !== this._openSeq) return;
      if (folder.group) groupFolders.add(folder.uuid);
      this.uuid = folder.uuid;
      this.name = folder.name;
      this.selectedIcon = folder.icon || 'folder';
      this.selectedColor = folder.color || 'text-warning';
      this.saved = false;
      this.updatePreviewIcon();
      this.$root.showModal();
    },
  };
};
