/**
 * The dashboard's Today card: one list of rows from every source, narrowed
 * in place by a quick filter. The server renders every row; this only
 * decides which ones show.
 *
 * `all` shows the first `limit` rows until the user asks for the rest,
 * `urgent` the urgent rows, any other value the rows of that source.
 *
 * A row that changes what the card lists (a task completed from it)
 * dispatches `today-rows-changed` on the window, and the card reloads from
 * `url`, keeping the filter it was on.
 */

// What the card showed before its last reload, for the fresh one to resume.
let keptView = null;

window.todayCard = function todayCard(limit, url) {
  return {
    filter: 'all',
    expanded: false,
    limit: limit,
    init() {
      const kept = keptView;
      keptView = null;
      if (!kept) return;
      // A source with no rows left has no filter any more.
      if (kept.filter === 'all' || this.hasFilter(kept.filter)) {
        this.filter = kept.filter;
        this.expanded = kept.expanded;
      }
    },
    hasFilter(filter) {
      return Array.from(this.$el.querySelectorAll('[data-today-filter]')).some(
        (button) => button.dataset.todayFilter === filter
      );
    },
    pick(filter) {
      this.filter = filter;
      this.expanded = false;
    },
    shows(source, urgent, index) {
      if (this.filter === 'all') return this.expanded || index < this.limit;
      if (this.filter === 'urgent') return urgent;
      return source === this.filter;
    },
    reload() {
      keptView = { filter: this.filter, expanded: this.expanded };
      this.$ajax(url, { target: 'dashboard-today' });
    },
  };
};
