// Mail rules form: simple/advanced mode, payload building, save.
// List-side methods (load, toggle, delete) live in mail_rules.js.
window.mailRulesFormMixin = function mailRulesFormMixin() {
  // `rulesConditionFields` is root state, read from the page: every field
  // with the operators it accepts, as services/rules/choices.py lists them.
  return {
    rulesCompatibleOps(field) {
      const entry = this.rulesConditionFields.find(f => f.value === field);
      return entry ? entry.ops.map(o => o.value) : [];
    },

    _rulesOp(op) {
      for (const field of this.rulesConditionFields) {
        const found = field.ops.find(o => o.value === op);
        if (found) return found;
      }
      return null;
    },

    rulesOpLabel(op) {
      return this._rulesOp(op)?.label || op.replace(/_/g, ' ');
    },

    rulesNeedsValue(op) {
      return this._rulesOp(op)?.takes_value ?? true;
    },

    // When the user switches the field, the previously-selected op may not
    // be valid for the new field (e.g. 'contains' on 'is_starred'). Reset
    // to the first compatible op and clear the value if it's no longer
    // needed, otherwise the form sits in an inconsistent state until the
    // user manually picks an op.
    rulesOnFieldChange() {
      const ops = this.rulesCompatibleOps(this.rulesForm.simpleCondition.field);
      if (!ops.includes(this.rulesForm.simpleCondition.op)) {
        this.rulesForm.simpleCondition.op = ops[0] || '';
      }
      if (!this.rulesNeedsValue(this.rulesForm.simpleCondition.op)) {
        this.rulesForm.simpleCondition.value = '';
      }
    },

    // An action on a label starts with the one its select shows.
    rulesOnActionTypeChange() {
      const action = this.rulesForm.simpleAction;
      if (this._rulesActsOnLabel(action.type) && !action.label_id) {
        action.label_id = this.rulesLabels()[0]?.uuid;
      }
    },

    _rulesActsOnLabel(type) {
      return type === 'add_label' || type === 'remove_label';
    },

    // What the simple form shows for a rule, or null when it cannot show all
    // of it: saving from there would drop the rest without a word.
    _rulesReadSimple(conditions, actions) {
      const condition = this._rulesReadSimpleCondition(conditions);
      if (!condition || !Array.isArray(actions) || actions.length !== 1) return null;
      const action = { ...actions[0] };
      if (this._rulesActsOnLabel(action.type)
          && !this.rulesLabels().some(label => label.uuid === action.label_id)) return null;
      return { condition, action };
    },

    _rulesReadSimpleCondition(node) {
      const { field, op, value, case_sensitive: caseSensitive, ...others } = node || {};
      if (!this.rulesCompatibleOps(field).includes(op)) return null;
      if (caseSensitive || Object.keys(others).length) return null;
      if (!this.rulesNeedsValue(op)) return { field, op, value: '' };
      if (op !== 'in_list') return typeof value === 'string' ? { field, op, value } : null;
      if (!Array.isArray(value)) return null;
      const text = value.join(', ');
      // An entry holding a comma ("Doe, Jane") would come back as two.
      const entries = this._rulesListEntries(text);
      const readsBack = entries.length === value.length && entries.every((entry, i) => entry === value[i]);
      return readsBack ? { field, op, value: text } : null;
    },

    _rulesListEntries(text) {
      return text.split(',').map(entry => entry.trim()).filter(Boolean);
    },

    _rulesShowSimple({ condition, action }) {
      this.rulesForm.mode = 'simple';
      this.rulesForm.simpleCondition = { ...condition };
      this.rulesForm.simpleAction = { ...action };
      // The condition field/op and the action label <select>s are populated
      // by x-for, so their <option>s don't exist yet when Alpine first binds
      // x-model as the form renders: `el.value = <stored>` no-ops on an
      // option-less <select> and it falls back to its first option
      // ("From"/"contains"). Re-assign once the options are in the DOM; fresh
      // object refs force x-model to re-sync, so the form shows the rule's
      // real values instead of the defaults.
      this.$nextTick(() => {
        this.rulesForm.simpleCondition = { ...condition };
        this.rulesForm.simpleAction = { ...action };
      });
    },

    rulesOpenForm(rule) {
      if (rule) {
        this.rulesEditing = JSON.parse(JSON.stringify(rule));
        const simple = this._rulesReadSimple(this.rulesEditing.conditions, this.rulesEditing.actions);
        if (simple) this._rulesShowSimple(simple);
        else this.rulesForm.mode = 'advanced';
        this.rulesForm.advancedConditionsText = JSON.stringify(this.rulesEditing.conditions, null, 2);
        this.rulesForm.advancedActionsText = JSON.stringify(this.rulesEditing.actions, null, 2);
      } else {
        this.rulesEditing = {
          name: '',
          is_enabled: true,
          is_final: false,
          conditions: {},
          actions: [],
        };
        this.rulesForm.mode = 'simple';
        this.rulesForm.simpleCondition = { field: 'from', op: 'contains', value: '' };
        this.rulesForm.simpleAction = { type: 'mark_read' };
        this.rulesForm.advancedConditionsText = '';
        this.rulesForm.advancedActionsText = '';
      }
      this.rulesForm.error = '';
    },

    rulesCancelEdit() {
      this.rulesEditing = null;
      this.rulesForm.error = '';
    },

    rulesSetMode(mode) {
      if (mode === this.rulesForm.mode) return;
      if (mode === 'advanced') {
        this.rulesForm.advancedConditionsText = JSON.stringify(this._rulesBuildSimpleConditions(), null, 2);
        this.rulesForm.advancedActionsText = JSON.stringify(this._rulesBuildSimpleActions(), null, 2);
        this.rulesForm.mode = mode;
        return;
      }
      const rule = this._rulesParseAdvanced();
      if (!rule) return;
      const simple = this._rulesReadSimple(rule.conditions, rule.actions);
      if (!simple) {
        this.rulesForm.error = gettext('Simple mode cannot show this whole rule: edit it here.');
        return;
      }
      this.rulesForm.error = '';
      this._rulesShowSimple(simple);
    },

    _rulesParseAdvanced() {
      try {
        return {
          conditions: JSON.parse(this.rulesForm.advancedConditionsText),
          actions: JSON.parse(this.rulesForm.advancedActionsText),
        };
      } catch (e) {
        this.rulesForm.error = gettext('Invalid JSON');
        return null;
      }
    },

    _rulesBuildSimpleConditions() {
      const c = { field: this.rulesForm.simpleCondition.field, op: this.rulesForm.simpleCondition.op };
      const { value } = this.rulesForm.simpleCondition;
      if (c.op === 'in_list') c.value = this._rulesListEntries(value);
      else if (this.rulesNeedsValue(c.op)) c.value = value;
      return c;
    },

    _rulesBuildSimpleActions() {
      const a = { type: this.rulesForm.simpleAction.type };
      if (this._rulesActsOnLabel(a.type)) a.label_id = this.rulesForm.simpleAction.label_id;
      if (a.type === 'move_to_folder') a.folder_id = this.rulesForm.simpleAction.folder_id;
      return [a];
    },

    rulesSyncAdvancedConditions() {
      try {
        JSON.parse(this.rulesForm.advancedConditionsText);
        this.rulesForm.error = '';
      } catch (e) {
        this.rulesForm.error = gettext('Invalid conditions JSON');
      }
    },

    rulesSyncAdvancedActions() {
      try {
        JSON.parse(this.rulesForm.advancedActionsText);
        this.rulesForm.error = '';
      } catch (e) {
        this.rulesForm.error = gettext('Invalid actions JSON');
      }
    },

    _rulesPayload() {
      const rule = this.rulesForm.mode === 'simple'
        ? { conditions: this._rulesBuildSimpleConditions(), actions: this._rulesBuildSimpleActions() }
        : this._rulesParseAdvanced();
      if (!rule) return null;
      return {
        name: this.rulesEditing.name,
        is_enabled: this.rulesEditing.is_enabled,
        is_final: this.rulesEditing.is_final,
        ...rule,
      };
    },

    async rulesSave() {
      if (this.rulesForm.saving) return;  // single-flight guard
      const body = this._rulesPayload();
      if (!body) return;
      this.rulesForm.saving = true;
      this.rulesForm.error = '';
      try {
        let resp;
        if (this.rulesEditing.uuid) {
          resp = await fetch(`/api/v1/mail/rules/${this.rulesEditing.uuid}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify(body),
          });
        } else {
          resp = await fetch('/api/v1/mail/rules', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCSRFToken() },
            body: JSON.stringify({ account: this.rulesAccount.uuid, ...body }),
          });
        }
        if (!resp.ok) {
          this.rulesForm.error = await window.apiErrorFrom(resp, gettext('Could not save.'));
          return;
        }
        this.rulesEditing = null;
        await this._loadRules();
      } catch (e) {
        this.rulesForm.error = (e && e.message) || gettext('Network error - please retry.');
      } finally {
        this.rulesForm.saving = false;
      }
    },
  };
};
