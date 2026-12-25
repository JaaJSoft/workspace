/**
 * Note (file) card popover - hover a graph node or an editor note-link to
 * preview a file's title, tags and first content line.
 *
 * One shared popover on the card_popover.js engine: the anchor may be a DOM
 * element or a synthetic { getBoundingClientRect() }, since the graph is
 * canvas-drawn and its nodes are not DOM elements.
 */

const _noteCard = window.createHoverCard({ className: 'note-card-popover', minSpace: 240, shared: true });

/**
 * Extract the target file UUID from a note-link href (/notes?file=<uuid>).
 * Pure (no DOM). Returns the canonical uuid string, or null when absent.
 */
function noteCardFileUuidFromHref(href) {
  const [address] = (href || '').split('#');
  const [, ...query] = address.split('?');
  const uuid = new URLSearchParams(query.join('?')).get('file');
  return window.isValidUuid(uuid) ? uuid : null;
}
window.noteCardFileUuidFromHref = noteCardFileUuidFromHref;

/** Show the card of file `uuid` next to `anchor`, after the hover delay. */
window._noteCardShow = function(anchor, uuid) {
  _noteCard.show(anchor, '/files/' + uuid + '/card');
};

window._noteCardScheduleHide = function() {
  _noteCard.scheduleHide();
};
