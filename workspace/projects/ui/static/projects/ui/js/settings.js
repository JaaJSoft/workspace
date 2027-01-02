// Settings page components for the projects module. Each section is an
// independent Alpine component; pure helpers are exported on
// window.projectSettingsHelpers for unit tests.

function settingsHeaders() {
  return {
    'Content-Type': 'application/json',
    'X-CSRFToken': getCSRFToken(),
  };
}

// A section's write, with `component.busy` up while it runs. A refusal throws
// what the server said, else a generic message.
async function settingsRequest(component, url, options) {
  component.busy = true;
  component.error = '';
  try {
    const resp = await fetch(url, options);
    if (!resp.ok) {
      throw new Error(await window.apiErrorFrom(resp, gettext('Request failed.')));
    }
    return resp;
  } finally {
    component.busy = false;
  }
}

// Puts the stored date back in an input whose change was refused: its binding
// writes it when the stored date changes, and it did not. A date typed since
// is left to its own request.
function restoreDateInput(input, typed, stored) {
  if (input.value === typed) input.value = stored || '';
}

// Loads a section's rows. `loaded` stays false when they could not be read:
// an empty section then means "unknown", not "none".
async function loadSettingsItems(component, url, failure) {
  try {
    const resp = await fetch(url);
    if (!resp.ok) {
      component.error = await window.apiErrorFrom(resp, failure);
      return;
    }
    component.items = await resp.json();
    component.loaded = true;
  } catch (e) {
    component.error = failure;
  }
}

// Preselect target for "delete column": nearest other column of the same
// category (previous sibling wins over next), else null.
function defaultMoveTarget(columns, uuid) {
  const index = columns.findIndex(function (c) {
    return c.uuid === uuid;
  });
  if (index === -1) return null;
  const category = columns[index].category;
  for (let i = index - 1; i >= 0; i--) {
    if (columns[i].category === category) return columns[i].uuid;
  }
  for (let i = index + 1; i < columns.length; i++) {
    if (columns[i].category === category) return columns[i].uuid;
  }
  return null;
}

// Mirrors the backend normalization; the API re-validates the format.
function normalizeProjectKey(value) {
  return String(value || '')
    .trim()
    .toUpperCase();
}

// *presets* are the stops of the done-retention slider; the stop after the
// last one means "always visible" ('' / null).
// Snaps to the nearest preset so an API-set value (e.g. 21) still lands on
// a valid stop instead of leaving the slider out of range.
function retentionSliderIndex(days, presets) {
  if (days === '' || days == null) return presets.length;
  const value = Number(days);
  let best = 0;
  for (let i = 1; i < presets.length; i++) {
    if (Math.abs(presets[i] - value) < Math.abs(presets[best] - value)) {
      best = i;
    }
  }
  return best;
}

function retentionDaysFromIndex(index, presets) {
  const i = Number(index);
  return i >= presets.length ? '' : String(presets[i]);
}

// Accessible name of a swatch in the colour pickers ('' is "no colour").
function colorAriaLabel(color) {
  if (!color) return gettext('No color');
  return interpolate(gettext('Color %(color)s'), { color: color }, true);
}

function doneCountLabel(item) {
  return interpolate(
    gettext('%(done)s/%(total)s done'),
    { done: item.done_task_count, total: item.task_count },
    true
  );
}

function projectSettingsGeneral(config) {
  return {
    name: '',
    description: '',
    key: '',
    // Select model: preset day count as a string, '' = always visible.
    doneRetentionDays: '',
    retentionPresets: [],
    // Select model: 'points' | 'hours', '' = estimation disabled.
    estimateUnit: '',
    saving: false,
    saved: false,
    error: '',
    writable: config.writable !== false,
    _savedForm: '',

    init() {
      const data = JSON.parse(
        document.getElementById('project-settings-data').textContent
      );
      this.name = data.name;
      this.description = data.description;
      this.key = data.key;
      this.doneRetentionDays =
        data.done_retention_days == null ? '' : String(data.done_retention_days);
      this.retentionPresets = JSON.parse(
        document.getElementById('retention-presets-data').textContent
      );
      this.estimateUnit = data.estimate_unit || '';
      this._savedForm = this._formState();
    },

    _formState() {
      return JSON.stringify([
        this.name,
        this.description,
        this.key,
        this.doneRetentionDays,
        this.estimateUnit,
      ]);
    },

    // Unsaved changes, which a re-render of the settings would throw away.
    hasDraft() {
      return this._formState() !== this._savedForm;
    },

    retentionIndex() {
      return retentionSliderIndex(this.doneRetentionDays, this.retentionPresets);
    },

    setRetentionIndex(index) {
      this.doneRetentionDays = retentionDaysFromIndex(index, this.retentionPresets);
    },

    retentionSliderLabel() {
      if (this.doneRetentionDays === '') return gettext('Always');
      const days = Number(this.doneRetentionDays);
      return interpolate(
        ngettext('%(count)s day', '%(count)s days', days),
        { count: days },
        true
      );
    },

    async save() {
      this.saving = true;
      this.error = '';
      this.saved = false;
      const sent = this._formState();
      try {
        const body = {
          name: this.name,
          description: this.description,
          key: normalizeProjectKey(this.key),
          done_retention_days:
            this.doneRetentionDays === '' ? null : Number(this.doneRetentionDays),
          estimate_unit: this.estimateUnit,
        };
        const resp = await fetch(config.apiBase, {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify(body),
        });
        if (!resp.ok) {
          throw new Error(await window.apiErrorFrom(resp, gettext('Could not save.')));
        }
        this._savedForm = sent;
        this.saved = true;
      } catch (e) {
        this.error = e.message;
      } finally {
        this.saving = false;
      }
    },
  };
}

// Spelled out in the confirmation dialog: the conversion moves tasks and
// retires sprints, and neither side is a plain field write the user can
// undo by clicking the other option.
function boardModelWarnings() {
  return {
    scrum: {
      title: gettext('Convert to scrum'),
      message: gettext(
        'Every task on a board column joins a new running sprint. Backlog tasks stay unplanned, and the board shows one sprint at a time.'
      ),
      okLabel: gettext('Convert to scrum'),
      icon: 'timer',
    },
    kanban: {
      title: gettext('Convert to kanban'),
      message: gettext(
        'The running sprint is closed and planned sprints are deleted, returning their tasks to the backlog pool. Tasks keep their columns and closed sprints stay as history.'
      ),
      okLabel: gettext('Convert to kanban'),
      icon: 'square-kanban',
    },
  };
}

function projectBoardModel(config) {
  return {
    type: config.current,
    busy: false,
    error: '',
    writable: config.writable !== false,

    async convertTo(target) {
      if (!this.writable || target === this.type || this.busy) return;
      const warning = boardModelWarnings()[target];
      const ok = await AppDialog.confirm({
        title: warning.title,
        message: warning.message,
        okLabel: warning.okLabel,
        okClass: 'btn-module',
        icon: warning.icon,
        iconClass: 'bg-module/15 text-module',
      });
      if (!ok) return;
      this.busy = true;
      this.error = '';
      try {
        const resp = await fetch(config.apiBase + '/convert', {
          method: 'POST',
          headers: settingsHeaders(),
          body: JSON.stringify({ type: target }),
        });
        if (!resp.ok) {
          throw new Error(await window.apiErrorFrom(resp, gettext('Could not convert.')));
        }
        window.location.reload();
      } catch (e) {
        this.error = e.message;
        this.busy = false;
      }
    },
  };
}

// Group attachment lives in the Access section: attached groups render as
// removable chips, additions come from the shared group selector. Every
// change PATCHes the full id list, no explicit save button.
function projectGroupAccess(config) {
  return {
    items: [],
    available: [],
    busy: false,
    saved: false,
    error: '',

    async init() {
      const data = JSON.parse(
        document.getElementById('project-settings-data').textContent
      );
      this.items = data.groups || [];
      try {
        const resp = await fetch('/api/v1/groups');
        if (resp.ok) this.available = await resp.json();
      } catch (e) {
        // Additions stay unavailable; attached chips still render and can
        // be removed.
      }
    },

    // Getter for the shared group selector: the groups not yet attached.
    selectableGroups() {
      const attached = this.items.map(function (g) {
        return String(g.id);
      });
      return this.available.filter(function (g) {
        return !attached.includes(String(g.id));
      });
    },

    // A change during an in-flight save would compute its list from items
    // that the pending PATCH is about to supersede, silently dropping that
    // change - hence the busy guard on both mutations.
    async addGroup(group) {
      if (this.busy) return;
      const already = this.items.some(function (g) {
        return String(g.id) === String(group.id);
      });
      if (already) return;
      await this.save(this.items.concat([{ id: group.id, name: group.name }]));
    },

    async removeGroup(group) {
      if (this.busy) return;
      await this.save(
        this.items.filter(function (g) {
          return String(g.id) !== String(group.id);
        })
      );
    },

    async save(next) {
      this.busy = true;
      this.error = '';
      this.saved = false;
      try {
        const resp = await fetch(config.apiBase, {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({
            groups: next.map(function (g) {
              return g.id;
            }),
          }),
        });
        if (!resp.ok) {
          throw new Error(await window.apiErrorFrom(resp, gettext('Could not save.')));
        }
        this.items = next;
        this.saved = true;
        refreshAssignableUsers(this, config.apiBase);
      } catch (e) {
        this.error = e.message;
      } finally {
        this.busy = false;
      }
    },
  };
}

function projectSettingsDanger(config) {
  return {
    busy: false,
    error: '',

    async archive(action) {
      this.busy = true;
      this.error = '';
      try {
        const resp = await fetch(config.apiBase, {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ is_archived: action === 'archive' }),
        });
        if (!resp.ok) {
          throw new Error(
            await window.apiErrorFrom(
              resp,
              action === 'unarchive'
                ? gettext('Could not unarchive the project.')
                : gettext('Could not archive the project.')
            )
          );
        }
        window.location.reload();
      } catch (e) {
        this.error = e.message;
        this.busy = false;
      }
    },

    // Not named destroy(): Alpine auto-invokes a destroy() method as a
    // teardown hook when the element leaves the DOM (view swaps).
    async deleteProject() {
      const ok = await AppDialog.confirm({
        title: gettext('Delete project'),
        message: interpolate(
          gettext('“%(name)s” and all of its tasks will be permanently deleted.'),
          { name: config.projectName },
          true
        ),
        okLabel: gettext('Delete project'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      this.busy = true;
      this.error = '';
      try {
        const resp = await fetch(config.apiBase, {
          method: 'DELETE',
          headers: settingsHeaders(),
        });
        if (!resp.ok) {
          throw new Error(
            await window.apiErrorFrom(resp, gettext('Could not delete the project.'))
          );
        }
        window.location.href = '/projects';
      } catch (e) {
        this.error = e.message;
        this.busy = false;
      }
    },
  };
}

// Columns and labels pick from the shared <tag-chip> palette, so a label
// and a chip rendered from it can never drift apart.
const COLUMN_COLORS = window.TAG_CHIP_COLORS.map((c) => c.value);

function projectColumns(config) {
  return {
    categoryLabel(category) {
      const labels = {
        backlog: pgettext('status category', 'Backlog'),
        active: pgettext('status category', 'Active'),
        done: pgettext('status category', 'Done'),
      };
      return labels[category] || category;
    },
    taskCountLabel(count) {
      return interpolate(
        ngettext('%(count)s task', '%(count)s tasks', count),
        { count: count },
        true
      );
    },
    columns: [],
    colors: COLUMN_COLORS,
    draggingColumn: null,
    adding: false,
    addForm: { name: '', category: 'active', color: '' },
    editing: null,
    editName: '',
    busy: false,
    error: '',

    init() {
      this.columns = JSON.parse(
        document.getElementById('columns-settings-data').textContent
      );
    },

    // Keeps the task modal's status select in sync: `statuses` lives on
    // the parent projectBoard scope.
    syncBoardStatuses() {
      this.statuses = this.columns.map(function (c) {
        return { uuid: c.uuid, name: c.name, category: c.category, color: c.color };
      });
    },

    request(url, options) {
      return settingsRequest(this, url, options);
    },

    async addColumn() {
      try {
        const resp = await this.request(config.apiBase + '/statuses', {
          method: 'POST',
          headers: settingsHeaders(),
          body: JSON.stringify({
            name: this.addForm.name.trim(),
            category: this.addForm.category,
            color: this.addForm.color,
          }),
        });
        const created = await resp.json();
        created.task_count = 0;
        this.columns.push(created);
        this.adding = false;
        this.addForm = { name: '', category: 'active', color: '' };
        this.syncBoardStatuses();
      } catch (e) {
        this.error = e.message;
      }
    },

    hasDraft() {
      return this.editing !== null || (this.adding && this.addForm.name.trim() !== '');
    },

    startEdit(column) {
      this.editing = column.uuid;
      this.editName = column.name;
    },

    async saveEdit(column) {
      if (this.editing !== column.uuid) return;
      const name = this.editName.trim();
      if (!name || name === column.name) {
        this.editing = null;
        return;
      }
      try {
        await this.request(projectRowUrl('statuses', column.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ name: name }),
        });
        column.name = name;
        if (this.editing === column.uuid) this.editing = null;
        this.syncBoardStatuses();
      } catch (e) {
        this.error = e.message;
      }
    },

    async setColor(column, color) {
      try {
        await this.request(projectRowUrl('statuses', column.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ color: color }),
        });
        column.color = color;
        this.syncBoardStatuses();
      } catch (e) {
        this.error = e.message;
      }
    },

    onColumnDragStart(event, uuid) {
      this.draggingColumn = uuid;
      event.dataTransfer.effectAllowed = 'move';
      event.dataTransfer.setData('text/plain', uuid);
    },

    async onColumnDrop(event, targetUuid) {
      const uuid = this.draggingColumn;
      this.draggingColumn = null;
      if (!uuid || uuid === targetUuid) return;
      const from = this.columns.findIndex(function (c) {
        return c.uuid === uuid;
      });
      const to = this.columns.findIndex(function (c) {
        return c.uuid === targetUuid;
      });
      if (from === -1 || to === -1) return;
      const previous = this.columns.slice();
      this.columns.splice(to, 0, this.columns.splice(from, 1)[0]);
      try {
        await this.request(config.apiBase + '/statuses/reorder', {
          method: 'POST',
          headers: settingsHeaders(),
          body: JSON.stringify({
            uuids: this.columns.map(function (c) {
              return c.uuid;
            }),
          }),
        });
        this.syncBoardStatuses();
      } catch (e) {
        this.error = e.message;
        this.columns = previous;
      }
    },

    async deleteColumn(column) {
      let moveTarget = null;
      if (column.task_count > 0) {
        const others = this.columns.filter(function (c) {
          return c.uuid !== column.uuid;
        });
        if (!others.length) {
          this.error = gettext('The last column cannot be deleted while it holds tasks.');
          return;
        }
        moveTarget = await AppDialog.select({
          title: gettext('Delete column'),
          message: interpolate(
            ngettext(
              '%(count)s task will move to:',
              '%(count)s tasks will move to:',
              column.task_count
            ),
            { count: column.task_count },
            true
          ),
          options: others.map(function (c) {
            return { value: c.uuid, label: c.name };
          }),
          value: defaultMoveTarget(this.columns, column.uuid) || others[0].uuid,
          okLabel: gettext('Delete'),
          okClass: 'btn-error',
          icon: 'trash-2',
          iconClass: 'bg-error/10 text-error',
        });
        if (!moveTarget) return;
      } else {
        const ok = await AppDialog.confirm({
          title: gettext('Delete column'),
          message: interpolate(
            gettext('Delete the empty column “%(name)s”?'),
            { name: column.name },
            true
          ),
          okLabel: gettext('Delete'),
          okClass: 'btn-error',
          icon: 'trash-2',
          iconClass: 'bg-error/10 text-error',
        });
        if (!ok) return;
      }
      let url = projectRowUrl('statuses', column.uuid);
      if (moveTarget) {
        url += '?move_to=' + moveTarget;
      }
      try {
        await this.request(url, {
          method: 'DELETE',
          headers: settingsHeaders(),
        });
        const target = this.columns.find(function (c) {
          return c.uuid === moveTarget;
        });
        if (target) target.task_count += column.task_count;
        this.columns = this.columns.filter(function (c) {
          return c.uuid !== column.uuid;
        });
        this.syncBoardStatuses();
      } catch (e) {
        this.error = e.message;
      }
    },
  };
}

function projectLabels(config) {
  return {
    items: [],
    loaded: false,
    colors: COLUMN_COLORS,
    adding: false,
    addForm: { name: '', color: '' },
    editing: null,
    editName: '',
    busy: false,
    error: '',

    init() {
      return this.load();
    },

    load() {
      return loadSettingsItems(
        this,
        config.apiBase + '/labels',
        gettext('Could not load labels.')
      );
    },

    syncBoardLabels() {
      // Rows never loaded say nothing of what the board already lists.
      if (!this.loaded) return;
      this.labels = this.items.map(function (l) {
        return { uuid: l.uuid, name: l.name, color: l.color };
      });
    },

    request(url, options) {
      return settingsRequest(this, url, options);
    },

    async addLabel() {
      try {
        const resp = await this.request(config.apiBase + '/labels', {
          method: 'POST',
          headers: settingsHeaders(),
          body: JSON.stringify({
            name: this.addForm.name.trim(),
            color: this.addForm.color,
          }),
        });
        const created = await resp.json();
        this.adding = false;
        this.addForm = { name: '', color: '' };
        if (this.loaded) this.items.push(created);
        else await this.load();
        this.syncBoardLabels();
      } catch (e) {
        this.error = e.message;
      }
    },

    hasDraft() {
      return this.editing !== null || (this.adding && this.addForm.name.trim() !== '');
    },

    startEdit(label) {
      this.editing = label.uuid;
      this.editName = label.name;
    },

    async saveEdit(label) {
      if (this.editing !== label.uuid) return;
      const name = this.editName.trim();
      if (!name || name === label.name) {
        this.editing = null;
        return;
      }
      try {
        await this.request(projectRowUrl('labels', label.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ name: name }),
        });
        label.name = name;
        if (this.editing === label.uuid) this.editing = null;
        this.syncBoardLabels();
      } catch (e) {
        this.error = e.message;
      }
    },

    async setColor(label, color) {
      try {
        await this.request(projectRowUrl('labels', label.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ color: color }),
        });
        label.color = color;
        this.syncBoardLabels();
      } catch (e) {
        this.error = e.message;
      }
    },

    async removeLabel(label) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete label'),
        message: interpolate(
          gettext('“%(name)s” will be removed from every task using it.'),
          { name: label.name },
          true
        ),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        await this.request(projectRowUrl('labels', label.uuid), {
          method: 'DELETE',
          headers: settingsHeaders(),
        });
        this.items = this.items.filter(function (l) {
          return l.uuid !== label.uuid;
        });
        this.syncBoardLabels();
      } catch (e) {
        this.error = e.message;
      }
    },
  };
}

function projectEpics(config) {
  return {
    doneCountLabel,
    items: [],
    loaded: false,
    colors: COLUMN_COLORS,
    query: '',
    openOnly: false,
    adding: false,
    addForm: { name: '', color: '', target_date: '', description: '' },
    editing: null,
    editName: '',
    editingDesc: null,
    descDraft: '',
    busy: false,
    error: '',

    init() {
      return this.load();
    },

    load() {
      return loadSettingsItems(
        this,
        config.apiBase + '/epics',
        gettext('Could not load epics.')
      );
    },

    // Mirrors the API ordering (target_date, then name) so a rename or a
    // date change doesn't leave the list out of sync with a fresh load.
    // Held while a row is being edited: moving it would take the focus from
    // its field, and save what is half typed.
    sortEpics() {
      if (this.editing !== null || this.editingDesc !== null) return;
      this.items.sort(function (a, b) {
        if (!!a.target_date !== !!b.target_date) {
          return a.target_date ? -1 : 1;
        }
        if (a.target_date && b.target_date && a.target_date !== b.target_date) {
          return a.target_date < b.target_date ? -1 : 1;
        }
        return a.name.localeCompare(b.name);
      });
    },

    syncBoardEpics() {
      // Rows never loaded say nothing of what the board already lists.
      if (!this.loaded) return;
      // this.epics is the parent projectBoard's array via Alpine's scope
      // chain (same shape as the epics-data payload).
      this.epics = this.items.map(function (e) {
        return {
          uuid: e.uuid,
          name: e.name,
          color: e.color,
          is_closed: e.is_closed,
          target_date: e.target_date || null,
        };
      });
    },

    request(url, options) {
      return settingsRequest(this, url, options);
    },

    progressPercent(epic) {
      if (!epic.task_count) return 0;
      return Math.round((epic.done_task_count / epic.task_count) * 100);
    },

    // ISO dates compare as strings; config.today is injected for tests and
    // defaults to today in the user's configured timezone, the one the
    // server judges overdue tasks in.
    isOverdue(epic) {
      const today = config.today || window.userTzDayKey(new Date());
      return !epic.is_closed && !!epic.target_date && epic.target_date < today;
    },

    // List filter: quick name search + "open only" switch. Purely visual -
    // items stays the full list so counts and syncBoardEpics see everything.
    visibleEpics() {
      const needle = this.query.trim().toLowerCase();
      return this.items.filter(
        (e) =>
          (!this.openOnly || !e.is_closed) &&
          (!needle || e.name.toLowerCase().includes(needle))
      );
    },

    async addEpic() {
      try {
        const resp = await this.request(config.apiBase + '/epics', {
          method: 'POST',
          headers: settingsHeaders(),
          body: JSON.stringify({
            name: this.addForm.name.trim(),
            color: this.addForm.color,
            target_date: this.addForm.target_date || null,
            description: this.addForm.description.trim(),
          }),
        });
        const created = await resp.json();
        this.adding = false;
        this.addForm = { name: '', color: '', target_date: '', description: '' };
        if (this.loaded) this.items.push(created);
        else await this.load();
        this.sortEpics();
        this.syncBoardEpics();
      } catch (e) {
        this.error = e.message;
      }
    },

    hasDraft() {
      const form = this.addForm;
      return (
        this.editing !== null ||
        this.editingDesc !== null ||
        (this.adding && (form.name.trim() !== '' || form.description.trim() !== ''))
      );
    },

    startEdit(epic) {
      this.editing = epic.uuid;
      this.editName = epic.name;
    },

    async saveEdit(epic) {
      if (this.editing !== epic.uuid) return;
      const name = this.editName.trim();
      if (!name || name === epic.name) {
        this.closeEdit(epic, 'editing');
        return;
      }
      try {
        await this.request(projectRowUrl('epics', epic.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ name: name }),
        });
        epic.name = name;
        this.closeEdit(epic, 'editing');
      } catch (e) {
        this.error = e.message;
      }
    },

    // Closes one editor ('editing' for the name, 'editingDesc') of this epic
    // only: another may have been opened since. The rows then take the order
    // held back meanwhile.
    closeEdit(epic, editor) {
      if (this[editor] === epic.uuid) this[editor] = null;
      this.sortEpics();
      this.syncBoardEpics();
    },

    startDescEdit(epic) {
      this.editingDesc = epic.uuid;
      this.descDraft = epic.description || '';
    },

    async saveDescEdit(epic) {
      if (this.editingDesc !== epic.uuid) return;
      const description = this.descDraft.trim();
      if (description === (epic.description || '')) {
        this.closeEdit(epic, 'editingDesc');
        return;
      }
      try {
        await this.request(projectRowUrl('epics', epic.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ description: description }),
        });
        epic.description = description;
        // Only a successful save closes the editor: on failure the open
        // textarea is what keeps the user's draft from being lost.
        this.closeEdit(epic, 'editingDesc');
      } catch (e) {
        this.error = e.message;
      }
    },

    async setColor(epic, color) {
      try {
        await this.request(projectRowUrl('epics', epic.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ color: color }),
        });
        epic.color = color;
        this.syncBoardEpics();
      } catch (e) {
        this.error = e.message;
      }
    },

    async toggleClosed(epic) {
      try {
        await this.request(projectRowUrl('epics', epic.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ is_closed: !epic.is_closed }),
        });
        epic.is_closed = !epic.is_closed;
        this.syncBoardEpics();
      } catch (e) {
        this.error = e.message;
      }
    },

    // Empty string clears the date (PATCH null); the value is unchanged
    // for the browser's own no-op change event.
    async setTargetDate(epic, input) {
      const typed = input.value;
      const targetDate = typed || null;
      if (targetDate === epic.target_date) return;
      try {
        await this.request(projectRowUrl('epics', epic.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ target_date: targetDate }),
        });
        epic.target_date = targetDate;
        this.sortEpics();
        this.syncBoardEpics();
      } catch (e) {
        this.error = e.message;
        restoreDateInput(input, typed, epic.target_date);
      }
    },

    async removeEpic(epic) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete epic'),
        message: interpolate(
          gettext('“%(name)s” will be deleted; its tasks are kept and ungrouped.'),
          { name: epic.name },
          true
        ),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        await this.request(projectRowUrl('epics', epic.uuid), {
          method: 'DELETE',
          headers: settingsHeaders(),
        });
        this.items = this.items.filter(function (e) {
          return e.uuid !== epic.uuid;
        });
        this.syncBoardEpics();
      } catch (e) {
        this.error = e.message;
      }
    },
  };
}

// Sprints are ordered by creation, so the last item is the reference for
// "what comes next": its trailing number is incremented ("Sprint 6" ->
// "Sprint 7", "2026-S3" -> "2026-S4", padding preserved), skipping names
// already taken. Without a trailing number the fallback is
// "Sprint <count+1>", subject to the same collision skip.
function nextSprintName(sprints) {
  const taken = new Set(sprints.map((s) => s.name));
  const last = sprints.length ? sprints[sprints.length - 1].name : '';
  const m = last.match(/^(.*?)(\d+)\s*$/);
  const base = m ? m[1] : 'Sprint ';
  let n = m ? parseInt(m[2], 10) + 1 : sprints.length + 1;
  const pad = m && m[2][0] === '0' ? m[2].length : 0;
  let candidate = base + String(n).padStart(pad, '0');
  while (taken.has(candidate)) {
    n += 1;
    candidate = base + String(n).padStart(pad, '0');
  }
  return candidate;
}

function addDays(isoDate, days) {
  const d = new Date(isoDate + 'T00:00:00');
  d.setDate(d.getDate() + days);
  const pad2 = (x) => String(x).padStart(2, '0');
  return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
}

// Suggested dates for a new sprint: it starts where the running sprint
// ends (or today), and lasts as long as the previous sprint did (two
// weeks when no sprint has both dates yet).
function suggestSprintDates(sprints, today) {
  const active = sprints.find((s) => s.state === 'active');
  const start = (active && active.end_date) || today;
  let length = 14;
  for (let i = sprints.length - 1; i >= 0; i--) {
    const s = sprints[i];
    if (s.start_date && s.end_date) {
      const days = Math.round(
        (new Date(s.end_date) - new Date(s.start_date)) / 86400000
      );
      if (days > 0) length = days;
      break;
    }
  }
  return { start_date: start, end_date: addDays(start, length) };
}

function projectSprints(config) {
  return {
    doneCountLabel,
    stateLabel(state) {
      const labels = {
        planned: pgettext('sprint state', 'Planned'),
        active: pgettext('sprint state', 'Active'),
        closed: pgettext('sprint state', 'Closed'),
      };
      return labels[state] || state;
    },
    items: [],
    query: '',
    hideClosed: true,
    adding: false,
    addForm: { name: '', goal: '', start_date: '', end_date: '' },
    editing: null,
    editName: '',
    editingGoal: null,
    goalDraft: '',
    busy: false,
    error: '',
    // The reading of the list asked last, a promise.
    loading: null,
    // Whether the add form is to open once that list is there.
    addAwaited: false,

    init() {
      return this.load();
    },

    // Asked again on every opening of the dialog: sprints are started and
    // completed from the board, behind its back.
    load() {
      this.loading = this.fetchSprints();
      return this.loading;
    },

    async fetchSprints() {
      try {
        const resp = await fetch(config.apiBase + '/sprints');
        if (resp.ok) this.items = await resp.json();
      } catch (e) {
        this.error = gettext('Could not load sprints.');
      }
    },

    request(url, options) {
      return settingsRequest(this, url, options);
    },

    // List filter mirroring the sprint switcher: a query searches the
    // whole list, closed history included; without one, closed sprints
    // obey the toggle. Purely visual - items stays the full list.
    visibleSprints() {
      const needle = this.query.trim().toLowerCase();
      if (needle) {
        return this.items.filter((s) => s.name.toLowerCase().includes(needle));
      }
      if (!this.hideClosed) return this.items;
      return this.items.filter((s) => s.state !== 'closed');
    },

    // The prefills are suggestions only - the name is focused and
    // selected in the template so typing replaces it wholesale.
    // They come from the list as it stands: opening the dialog has just
    // asked for it again.
    async openAdd() {
      this.addAwaited = true;
      await this.loading;
      // Opened by hand meanwhile, and maybe cancelled since.
      if (this.addAwaited && !this.adding) this.toggleAdd();
    },

    toggleAdd() {
      this.addAwaited = false;
      if (this.adding) {
        this.adding = false;
        return;
      }
      const today = window.userTzDayKey(new Date());
      const dates = suggestSprintDates(this.items, today);
      this.addForm = {
        name: nextSprintName(this.items),
        goal: '',
        start_date: dates.start_date,
        end_date: dates.end_date,
      };
      this.adding = true;
    },

    async addSprint() {
      try {
        const resp = await this.request(config.apiBase + '/sprints', {
          method: 'POST',
          headers: settingsHeaders(),
          body: JSON.stringify({
            name: this.addForm.name.trim(),
            goal: this.addForm.goal.trim(),
            start_date: this.addForm.start_date || null,
            end_date: this.addForm.end_date || null,
          }),
        });
        this.items.push(await resp.json());
        this.adding = false;
        this.addForm = { name: '', goal: '', start_date: '', end_date: '' };
      } catch (e) {
        this.error = e.message;
      }
    },

    startEdit(sprint) {
      this.editing = sprint.uuid;
      this.editName = sprint.name;
    },

    async saveEdit(sprint) {
      if (this.editing !== sprint.uuid) return;
      const name = this.editName.trim();
      if (!name || name === sprint.name) {
        this.editing = null;
        return;
      }
      try {
        await this.request(projectRowUrl('sprints', sprint.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ name: name }),
        });
        sprint.name = name;
        if (this.editing === sprint.uuid) this.editing = null;
      } catch (e) {
        this.error = e.message;
      }
    },

    startGoalEdit(sprint) {
      this.editingGoal = sprint.uuid;
      this.goalDraft = sprint.goal || '';
    },

    async saveGoalEdit(sprint) {
      if (this.editingGoal !== sprint.uuid) return;
      const goal = this.goalDraft.trim();
      if (goal === (sprint.goal || '')) {
        this.editingGoal = null;
        return;
      }
      try {
        await this.request(projectRowUrl('sprints', sprint.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ goal: goal }),
        });
        sprint.goal = goal;
        // Only a successful save closes the editor: on failure the open
        // textarea is what keeps the user's draft from being lost.
        if (this.editingGoal === sprint.uuid) this.editingGoal = null;
      } catch (e) {
        this.error = e.message;
      }
    },

    async setDate(sprint, field, input) {
      const typed = input.value;
      try {
        await this.request(projectRowUrl('sprints', sprint.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ [field]: typed || null }),
        });
        sprint[field] = typed || null;
      } catch (e) {
        this.error = e.message;
        restoreDateInput(input, typed, sprint[field]);
      }
    },

    async removeSprint(sprint) {
      const ok = await AppDialog.confirm({
        title: gettext('Delete sprint'),
        message: interpolate(
          gettext('“%(name)s” will be deleted; its tasks are kept and leave the sprint.'),
          { name: sprint.name },
          true
        ),
        okLabel: gettext('Delete'),
        okClass: 'btn-error',
        icon: 'trash-2',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        await this.request(projectRowUrl('sprints', sprint.uuid), {
          method: 'DELETE',
          headers: settingsHeaders(),
        });
        this.items = this.items.filter(function (s) {
          return s.uuid !== sprint.uuid;
        });
      } catch (e) {
        this.error = e.message;
      }
    },
  };
}

// The board's assignee pickers (its `members`, reached through the Alpine
// scope) offer every user of the project, the attached groups' included. After
// a change of who has access they are asked again from the server, which
// alone knows who keeps access through a group.
async function refreshAssignableUsers(component, apiBase) {
  try {
    const resp = await fetch(apiBase + '/users');
    if (resp.ok) component.members = await resp.json();
  } catch (e) {
    // The pickers catch up on the next page load.
  }
}

function projectMembers(config) {
  return {
    roleLabel(role) {
      const labels = {
        admin: pgettext('project role', 'Admin'),
        member: pgettext('project role', 'Member'),
      };
      return labels[role] || role;
    },
    items: [],
    busy: false,
    error: '',

    async init() {
      try {
        const resp = await fetch(config.apiBase + '/members');
        if (resp.ok) this.items = await resp.json();
      } catch (e) {
        this.error = gettext('Could not load members.');
      }
    },

    syncBoardMembers() {
      return refreshAssignableUsers(this, config.apiBase);
    },

    request(url, options) {
      return settingsRequest(this, url, options);
    },

    // The name people know a member by; the username for one who gave none.
    memberName(member) {
      const user = member.user;
      return [user.first_name, user.last_name].filter(Boolean).join(' ') || user.username;
    },

    async addMember(user) {
      // The shared user selector does not know who is already a member.
      const already = this.items.some(function (m) {
        return String(m.user.id) === String(user.id);
      });
      if (already) return;
      try {
        const resp = await this.request(config.apiBase + '/members', {
          method: 'POST',
          headers: settingsHeaders(),
          body: JSON.stringify({ user: user.id, role: 'member' }),
        });
        this.items.push(await resp.json());
        await this.syncBoardMembers();
      } catch (e) {
        this.error = e.message;
      }
    },

    async changeRole(member, role) {
      try {
        const resp = await this.request(projectRowUrl('members', member.uuid), {
          method: 'PATCH',
          headers: settingsHeaders(),
          body: JSON.stringify({ role: role }),
        });
        const updated = await resp.json();
        member.role = updated.role;
      } catch (e) {
        this.error = e.message;
        // Refetch from server truth: same-reference slice() would not
        // re-render the keyed x-for, leaving the refused value displayed.
        await this.init();
      }
    },

    async removeMember(member) {
      const ok = await AppDialog.confirm({
        title: gettext('Remove member'),
        message: interpolate(
          gettext('Remove %(username)s from this project?'),
          { username: member.user.username },
          true
        ),
        okLabel: pgettext('project member', 'Remove'),
        okClass: 'btn-error',
        icon: 'user-minus',
        iconClass: 'bg-error/10 text-error',
      });
      if (!ok) return;
      try {
        await this.request(projectRowUrl('members', member.uuid), {
          method: 'DELETE',
          headers: settingsHeaders(),
        });
        this.items = this.items.filter(function (m) {
          return m.uuid !== member.uuid;
        });
        await this.syncBoardMembers();
      } catch (e) {
        this.error = e.message;
      }
    },
  };
}

window.projectSettingsGeneral = projectSettingsGeneral;
window.projectBoardModel = projectBoardModel;
window.projectGroupAccess = projectGroupAccess;
window.projectSettingsDanger = projectSettingsDanger;
window.projectColumns = projectColumns;
window.projectLabels = projectLabels;
window.projectEpics = projectEpics;
window.projectSprints = projectSprints;
window.projectMembers = projectMembers;
window.colorAriaLabel = colorAriaLabel;
window.projectSettingsHelpers = {
  defaultMoveTarget: defaultMoveTarget,
  normalizeProjectKey: normalizeProjectKey,
  retentionSliderIndex: retentionSliderIndex,
  retentionDaysFromIndex: retentionDaysFromIndex,
  nextSprintName: nextSprintName,
  suggestSprintDates: suggestSprintDates,
  boardModelWarnings,
};
