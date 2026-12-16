/**
 * The part of the viewport a floating panel may use.
 *
 * A page spans the whole screen, and a phone draws its own bars over the
 * edges: window.innerHeight counts what the gesture bar covers. A panel placed
 * against it puts its last entry under that bar. A context menu keeps itself in
 * view (`.floating-panel`, ui/partials/context_menu_panel.html) and needs
 * nothing from here. This is for the panel a script has to place itself,
 * because it picks a side of its trigger: a hover card, the emoji picker.
 *
 * It is the one script that reads window.innerWidth and window.innerHeight.
 */
(function () {
  // Only a style can read the insets: the stylesheet copies them into custom
  // properties of the root (Safe areas, scripts/frontend/input.css).
  function inset(style, side) {
    return parseFloat(style.getPropertyValue('--safe-area-' + side)) || 0;
  }

  // Its edges, in the client coordinates a pointer event and
  // getBoundingClientRect() speak.
  window.safeViewport = function safeViewport() {
    const style = getComputedStyle(document.documentElement);
    return {
      top: inset(style, 'top'),
      left: inset(style, 'left'),
      right: window.innerWidth - inset(style, 'right'),
      bottom: window.innerHeight - inset(style, 'bottom'),
    };
  };
})();
