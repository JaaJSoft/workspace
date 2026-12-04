// Global clipboard for cut/copy/paste operations
window.fileClipboard = {
  items: [],  // Array of {uuid, name, nodeType}
  // A whole listing in place of items: {query, count, sourceFolder}.
  listing: null,
  mode: null, // 'cut' or 'copy'

  cut(items, listing = null) {
    this.items = items;
    this.listing = listing;
    this.mode = 'cut';
    window.dispatchEvent(new CustomEvent('clipboard-changed'));
  },

  copy(items, listing = null) {
    this.items = items;
    this.listing = listing;
    this.mode = 'copy';
    window.dispatchEvent(new CustomEvent('clipboard-changed'));
  },

  clear() {
    this.items = [];
    this.listing = null;
    this.mode = null;
    window.dispatchEvent(new CustomEvent('clipboard-changed'));
  },

  hasItems() {
    return this.items.length > 0 || this.listing !== null;
  },

  getItems() {
    return this.items;
  },

  getListing() {
    return this.listing;
  },

  isCopy() {
    return this.mode === 'copy';
  }
};
