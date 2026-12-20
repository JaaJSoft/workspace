// The sentinel at the end of a page of photos, which appends the next page
// as it scrolls into view. Shared by the Photos pages and by the page of a
// public album link. A timeline opened on a date has a second one above the
// grid (`newer`), which puts the newer photos on top as the viewer scrolls up.

// The two sentinels load one after the other. The one below swaps
// #timeline-grid, and alpine-ajax forgets a target still waiting for its
// answer once another request takes an element holding it: #timeline-newer,
// inside the grid, would lose the page the one above was fetching.
let timelineLoads = Promise.resolve();

// What scrolls a part of the timeline: #photos-content, or a panel of the
// page scrolling on its own (data-scroll-root, the Map page's grid). A page
// without one (a public album link) scrolls the viewport: null.
function timelineScrollRoot(el) {
  return el.closest('[data-scroll-root]') || el.closest('#photos-content');
}

// Each page ends with its own sentinel, which the next page replaces: the
// observer lives and dies with the element it watches, so there is never
// more than one, and never one watching a page that is already loaded.
window.timelineSentinel = function timelineSentinel(url, newer = false) {
  // The load under way, for whoever asks while it runs. Off the component:
  // nothing renders from it.
  let underWay = null;

  return {
    loading: false,
    _observer: null,
    _gone: false,

    init() {
      if (!('IntersectionObserver' in window)) return;
      // Observed against the scroll container, not the viewport: the margin
      // only reaches ahead of the fold relative to the root, and the
      // viewport never scrolls on the Photos pages. A null root stands for
      // the viewport.
      const root = this._scrollRoot();
      this._observer = new IntersectionObserver(
        (entries) => {
          if (entries.some((entry) => entry.isIntersecting)) this.load();
        },
        { root, rootMargin: newer ? '800px 0px 0px 0px' : '0px 0px 800px 0px' },
      );
      this._observer.observe(this.$el);
    },

    destroy() {
      this._gone = true;
      if (this._observer) this._observer.disconnect();
    },

    _scrollRoot() {
      return timelineScrollRoot(this.$el);
    },

    // Resolves once the page is in, or the load failed. The viewer waits on
    // it to step past the last photo loaded (file_viewer.js): asked while a
    // load runs, it answers with that load.
    load() {
      if (!underWay) {
        underWay = this._load().finally(() => {
          underWay = null;
        });
      }
      return underWay;
    },

    async _load() {
      this.loading = true;
      // A load waiting its turn is dropped once its sentinel is gone: the
      // listing it was for has been swapped for another.
      const run = () => {
        if (this._gone) return undefined;
        if (newer) return this._prepend();
        return this.$ajax(url, { targets: ['timeline-grid', 'timeline-more'], focus: false });
      };
      const done = timelineLoads.then(run);
      timelineLoads = done.catch(() => {});
      try {
        await done;
      } catch (_) {
        // The button stays for a retry; the observer will not fire again
        // while the sentinel sits still in view.
      }
      this.loading = false;
    },

    // Photos put above the fold push the ones on screen down, unless the
    // browser anchors the scroll itself (it does not at the very top, where
    // a timeline opened on a date starts). The topmost photo is measured
    // right before the merge (ajax:merge, once the answer is in, so a scroll
    // made while it was on its way stays) and after it, and the scroll takes
    // up whatever it moved.
    async _prepend() {
      const scroller = this._scrollRoot() || document.scrollingElement;
      const run = document.getElementById('timeline-newer');
      let anchor = null;
      let before = 0;
      const measure = () => {
        anchor = document.querySelector('#timeline-grid [data-uuid]');
        if (anchor) before = anchor.getBoundingClientRect().top;
      };
      if (run) run.addEventListener('ajax:merge', measure, { once: true });
      try {
        await this.$ajax(url, { targets: ['timeline-newer', 'timeline-less'], focus: false });
      } finally {
        if (run) run.removeEventListener('ajax:merge', measure);
      }
      if (!anchor || !anchor.isConnected) return;
      const shift = anchor.getBoundingClientRect().top - before;
      if (shift) scroller.scrollBy({ top: shift, behavior: 'instant' });
    },
  };
};
