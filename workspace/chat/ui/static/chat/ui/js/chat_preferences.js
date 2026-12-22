// ── Chat Preferences ──────────────────────────────────────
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
    reasoningEffort: 'auto',
};
// Initial prefs are embedded server-side via |json_script (index.html and
// room.html). Reading them synchronously means the first Alpine paint
// already has the right density flags - no reshuffle once a fetch lands.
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

// The levels an assistant can be asked to reason at, in order, as
// {value, label}.
window.chatReasoningLevels = JSON.parse(
    document.getElementById('reasoning-efforts-data')?.textContent || '[]',
);

// What a request that has an assistant answer says of its reasoning: nothing
// on `auto`, which leaves it to the model.
window.chatReasoningFields = function chatReasoningFields() {
    const effort = window._chatPrefsCache.reasoningEffort;
    return window.chatReasoningLevels.some((level) => level.value === effort)
        ? { reasoning_effort: effort }
        : {};
};

window.chatPreferences = function chatPreferences() {
    let _saveTimer = null;

    return {
        prefs: { ...window._chatPrefsCache },
        callSounds: (function () {
            const el = document.getElementById('call-sounds-enabled-data');
            return el ? JSON.parse(el.textContent) : true;
        })(),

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

        saveCallSounds(value) {
            this.callSounds = value;
            // Apply live: the call-sounds engine reads its enabled flag from the
            // json_script seed only at init, so without this a toggle would not
            // take effect until the page reloads (the toggle and calls now live
            // on the same page).
            if (window.chatCallSounds) window.chatCallSounds.setEnabled(value);
            window.saveUserSetting('chat', 'call_sounds', value).catch(function() {});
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
