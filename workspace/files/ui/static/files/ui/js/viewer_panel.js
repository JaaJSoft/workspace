// Shared loading logic for the hosts of the #viewer-panel element: the
// Files viewer (inline, or the modal chat and projects open attachments
// in) and the notes editor pane. Spread into the host component
// (`...viewerPanelMixin()`) and bind both guards on the component root:
// `@ajax:missing="_viewerMissing($event)" @ajax:merge="_viewerMerge($event)"`.
//
// Loads go through alpine-ajax into the #viewer-panel element every viewer
// response carries (see render_viewer_panel in workspace/files/ui/viewers.py),
// so for that element only the most recently issued request merges: a slow
// earlier response can neither paint its markup nor execute its scripts.
// Viewer <script> elements execute in place inside the merged panel (fragment
// parsing keeps them live, unlike innerHTML) and leave with the next swap.
//
// An editor in the panel is asked before it goes (viewerPanelMayLeave):
// the host calls it on every path the user takes away from the file.
window.viewerPanelMixin = function viewerPanelMixin() {
  // The addresses asked for and not answered yet, a canceled load's included.
  const inFlight = new Set();

  return {
    viewerLoading: false,
    viewerError: null,
    // Load-vs-load staleness is arbitrated by alpine-ajax (newest request
    // per target wins). This pair covers what that cannot see: a superseded
    // load's completion must not clear the spinner the winning load still
    // owns, and a load canceled by teardown (modal closed, note deleted)
    // must not merge its late response - _viewerActiveSeq trails the seq of
    // the most recently issued load, so the two diverge exactly when a
    // cancel happened after that load went out.
    _viewerStateSeq: 0,
    _viewerActiveSeq: 0,

    // A question about leaving is on screen: another close waits for it.
    _viewerLeaveAsked: false,

    _viewerPanelId() { return 'viewer-panel'; },

    // What the viewer in the panel needs done before it goes: an editor
    // holding unsaved changes answers viewer-leaving by pushing into
    // detail.holds a function that saves or asks, and resolves to whether
    // the viewer may go. Empty when nothing would be lost.
    viewerPanelHolds() {
      const holds = [];
      window.dispatchEvent(new CustomEvent('viewer-leaving', {
        detail: { panel: this._viewerPanelId(), holds },
      }));
      return holds;
    },

    // Whether the editor in the panel is read-only under someone else's lock
    // (lock_banner.html, or the office editor's root): loading it again is what makes it editable once
    // they let go.
    viewerPanelLocked() {
      const panel = document.getElementById(this._viewerPanelId());
      return !!(panel && panel.querySelector('[data-viewer-locked]'));
    },

    // Whether the panel may be closed or replaced now. Every path the user
    // takes away from an editor asks it first: clearViewerPanel() disposes
    // what is on screen and cannot ask anything.
    async viewerPanelMayLeave() {
      if (this._viewerLeaveAsked) return false;
      const holds = this.viewerPanelHolds();
      if (!holds.length) return true;
      this._viewerLeaveAsked = true;
      try {
        for (const hold of holds) {
          if (!await hold()) return false;
        }
        return true;
      } finally {
        this._viewerLeaveAsked = false;
      }
    },

    // Empty the panel after letting the mounted viewer dispose (Monaco and
    // Crepe listen for viewer-cleanup). The panel element itself stays in
    // the DOM: it is the id anchor the next merge replaces. The event names
    // the panel, so a viewer mounted in another one - the note under a
    // modal - stays up.
    clearViewerPanel() {
      window.dispatchEvent(new CustomEvent('viewer-cleanup', { detail: { panel: this._viewerPanelId() } }));
      const panel = document.getElementById(this._viewerPanelId());
      if (panel) panel.replaceChildren();
    },

    // Teardown for close/delete/destroy paths: cancel any in-flight load,
    // then dispose and empty the panel. Distinct from the clear inside
    // loadViewerPanel, which must NOT cancel the load it is preparing.
    teardownViewerPanel() {
      this.cancelViewerLoad();
      this.clearViewerPanel();
    },

    // alpine-ajax exposes no abort handle, so a canceled load's request
    // still completes - this makes its completion inert: _viewerMerge
    // refuses the response and the seq checks in loadViewerPanel leave the
    // flags alone.
    cancelViewerLoad() {
      ++this._viewerStateSeq;
      this.viewerLoading = false;
    },

    // Bound to @ajax:missing on the host component's root. alpine-ajax's default for
    // a 2xx response that lacks the target id (login redirect, error page)
    // is to REMOVE the live target; cancelling keeps the panel and turns the
    // response into "nothing merged" instead of a thrown RenderError.
    _viewerMissing(event) {
      if (event.detail && event.detail.target
          && event.detail.target.id === this._viewerPanelId()) {
        event.preventDefault();
      }
    },

    // Bound to @ajax:merge on the host component's root. Only the most
    // recently issued request ever reaches the merge stage, so a seq behind
    // the current one means that load was canceled after being issued - its
    // response must neither mount markup nor run scripts.
    _viewerMerge(event) {
      if (event.target && event.target.id === this._viewerPanelId()
          && this._viewerActiveSeq !== this._viewerStateSeq) {
        event.preventDefault();
      }
    },

    // Returns whether this load's response was merged into the panel.
    async loadViewerPanel(url) {
      const seq = ++this._viewerStateSeq;
      this._viewerActiveSeq = seq;
      this.clearViewerPanel();
      this.viewerError = null;
      this.viewerLoading = true;
      let merged = false;
      // alpine-ajax hands a GET the answer of the one already in flight for
      // the same address. A load started over wants a newer answer than that
      // one, so it goes out under an address of its own.
      const address = inFlight.has(url)
        ? url + (url.includes('?') ? '&' : '?') + 'load=' + seq
        : url;
      inFlight.add(address);
      try {
        const render = await this.$ajax(address, {
          target: this._viewerPanelId(),
          focus: false,
        });
        if (seq !== this._viewerStateSeq) return false;
        merged = (render || []).some(Boolean);
        if (!merged) {
          // The guarded ajax:missing path above: nothing merged, panel kept.
          this.viewerError = gettext('Failed to load viewer');
        }
      } catch (err) {
        if (seq !== this._viewerStateSeq) return false;
        this.viewerError = err.message || gettext('Failed to load viewer');
      } finally {
        inFlight.delete(address);
      }
      this.viewerLoading = false;
      return merged;
    },
  };
};
