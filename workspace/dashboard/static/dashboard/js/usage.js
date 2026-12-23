/**
 * The workspace usage popover. The first time it opens, every count runs up
 * from zero to its `data-usage-count` and the storage bar, there only when
 * the user has a quota, fills to its `data-storage-percent`.
 */
const USAGE_COUNT_DURATION = 600;

window.usagePopover = function usagePopover() {
  return {
    open: false,
    animated: false,
    toggle() {
      this.open = !this.open;
      if (!this.open) return;
      this.$nextTick(() => {
        if (this.animated) return;
        this.animated = true;
        this._animateCounts();
        this._animateStorage();
      });
    },
    _animateCounts() {
      for (const el of this.$root.querySelectorAll('[data-usage-count]')) {
        const target = parseInt(el.dataset.usageCount, 10) || 0;
        if (target === 0) {
          el.textContent = '0';
          continue;
        }
        this._countUp(el, target);
      }
    },
    _countUp(el, target) {
      const start = performance.now();

      function tick(now) {
        const progress = Math.min((now - start) / USAGE_COUNT_DURATION, 1);
        const eased = 1 - Math.pow(1 - progress, 3);
        el.textContent = Math.round(eased * target).toLocaleString(window.getUserLocale());
        if (progress < 1) requestAnimationFrame(tick);
      }
      requestAnimationFrame(tick);
    },
    _animateStorage() {
      const bar = this.$refs.storageBar;
      if (!bar) return;
      requestAnimationFrame(() => {
        bar.style.width = bar.dataset.storagePercent + '%';
      });
    },
  };
};
