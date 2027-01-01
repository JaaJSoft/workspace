// ── Chat Preferences ──────────────────────────────────────
// The levels an assistant can be asked to reason at, in order, as
// {value, label, is_default}.
window.chatReasoningLevels = JSON.parse(
    document.getElementById('reasoning-efforts-data')?.textContent || '[]',
);

window._chatPrefsDefaults = {
    compactConversationList: false,
    compactMessageView: false,
    showThreadRepliesInline: false,
    // slide | pop | fade | bounce | none - the CSS in chat.css keys the
    // entrance keyframes on this value.
    messageAnimation: 'slide',
    // rendered | markdown - how the desktop composer edits the message.
    composerMode: 'rendered',
    // auto, or one of chatReasoningLevels - how long an assistant thinks.
    reasoningEffort: window.chatReasoningLevels.find((level) => level.is_default)?.value ?? 'auto',
};
// Initial prefs are embedded server-side via |json_script. Reading them
// synchronously means the first Alpine paint already has the right density
// flags - no reshuffle once a fetch lands.
(function bootChatPrefs() {
    let initial = {};
    const el = document.getElementById('chat-prefs-data');
    if (el) {
        try { initial = JSON.parse(el.textContent) || {}; } catch (e) { initial = {}; }
    }
    window._chatPrefsCache = { ...window._chatPrefsDefaults, ...initial };
})();

// Helper to update a single chat preference from anywhere. Mutates the cache,
// persists via the same endpoint as `chatPreferences()._saveRemote`, and
// broadcasts the change so any Alpine component listening to
// `chat:preferences-changed` re-renders.
window.updateChatPref = function updateChatPref(key, value) {
    window._chatPrefsCache = { ...window._chatPrefsCache, [key]: value };
    window.saveUserSetting('chat', 'preferences', window._chatPrefsCache).catch(function() {});
    window.dispatchEvent(new CustomEvent('chat:preferences-changed', { detail: window._chatPrefsCache }));
};

// What a request that has an assistant answer says of its reasoning. The server
// knows the preference, but a level picked just before sending may still be on
// its way there.
window.chatReasoningFields = function chatReasoningFields() {
    const effort = window._chatPrefsCache.reasoningEffort;
    return effort === 'auto' || window.chatReasoningLevels.some((level) => level.value === effort)
        ? { reasoning_effort: effort }
        : {};
};

window.chatPreferences = function chatPreferences() {
    let _saveTimer = null;

    return {
        prefs: { ...window._chatPrefsCache },

        init() {
            window.addEventListener('chat:preferences-changed', function(e) {
                this.prefs = { ...e.detail };
            }.bind(this));
        },

        update(key, value) {
            this.prefs[key] = value;
            this._saveRemote();
            this._broadcast();
        },

        // For a preference the server applies when it renders the message
        // list, so the list has to be refetched for it to take effect.
        //
        // The write cannot be debounced like update()'s: the filter runs
        // server-side, so a refetch issued before the PUT lands would come
        // back filtered by the old value. Await the write, then ask chatApp
        // for its incremental refresh - which preserves scroll position,
        // unlike a full reload.
        async updateAndSync(key, value) {
            this.prefs[key] = value;
            this._broadcast();
            clearTimeout(_saveTimer);
            try {
                await window.saveUserSetting('chat', 'preferences', this.prefs);
            } catch (e) {
                // The toggle did not stick; skip the refetch rather than
                // repaint the list with the value the server still holds.
                console.error('Failed to save preference', e);
                return;
            }
            window.dispatchEvent(new CustomEvent('chat:refresh-messages'));
        },

        _broadcast() {
            window._chatPrefsCache = { ...this.prefs };
            window.dispatchEvent(new CustomEvent('chat:preferences-changed', { detail: this.prefs }));
        },

        _saveRemote() {
            clearTimeout(_saveTimer);
            _saveTimer = setTimeout(function() {
                window.saveUserSetting('chat', 'preferences', this.prefs).catch(function() {});
            }.bind(this), 500);
        },
    };
};
