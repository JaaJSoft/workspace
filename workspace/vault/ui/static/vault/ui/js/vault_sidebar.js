// The collapse state of the vault's sidebar, on both of its screens.
//
// It has its own component rather than living on the page's, for the reason
// the file browser's does: the sidebar carries x-show bindings on
// <i data-lucide> elements, Lucide replaces those nodes at boot, and a
// binding whose nearest x-data is several levels up fails its first
// evaluation against the replaced node. A scope on the sidebar itself is
// always there before the swap.
//
// Everything else the sidebar reads - the views, the countdown, the
// preferences - is inherited from the page's component, which is this one's
// ancestor.
window.vaultSidebar = function vaultSidebar() {
  const narrow = window.matchMedia(window.sidebarPreference.narrowQuery);

  return {
    // Below `lg` the drawer is off-canvas, and opened it is the full
    // sidebar whatever the desktop preference says.
    ...window.sidebarPreference.drawerMixin('vault'),

    // The mixin asks the media query on every read, which Alpine cannot
    // track: a window resized across `lg` would keep the shape it had. A
    // reactive copy of the answer makes the bindings follow the resize.
    narrow: narrow.matches,

    isMobile() {
      return this.narrow;
    },

    // The sidebar is built again on every unlock (an x-if), so the listener
    // goes with it.
    init() {
      this._onNarrowChange = (event) => {
        this.narrow = event.matches;
      };
      narrow.addEventListener('change', this._onNarrowChange);
    },

    // A lock takes the sidebar away, the idle timer's as much as the button.
    // The drawer's checkbox lives outside it and outlives it: left checked,
    // the next unlock on a phone would open the drawer over the listing.
    destroy() {
      narrow.removeEventListener('change', this._onNarrowChange);
      this.closeDrawer();
    },

    // Choosing a view, a tag or a vault on a phone lands on the listing
    // rather than leaving the drawer over it. Harmless on a desktop, where
    // the drawer is open whatever its toggle says.
    closeDrawer() {
      const toggle = document.getElementById('vault-drawer');
      if (toggle) toggle.checked = false;
    },
  };
};
