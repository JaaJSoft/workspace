// Behaviour of a bottom sheet (`ui/partials/bottom_sheet.html`): drag it down
// to close, and close it once the page widens past `lg`.
// Classic script: exposes window.attachBottomSheet.
//
// The whole `.modal-box` is the grip, so it must not scroll: give it
// `touch-none`, or the browser takes a vertical swipe for a pan and cancels it.

window.attachBottomSheet = function attachBottomSheet(dialog) {
  const sheet = dialog.querySelector('.modal-box');
  // Tailwind's `lg`, where the partial's `lg:hidden` hides the sheet: hidden
  // but still modal, an open one would block the whole page.
  const WIDE_QUERY = '(min-width: 64rem)';
  // Below this a press is still a tap, so the row under the finger gets its click.
  const SLOP_PX = 8;
  const CLOSE_FRACTION = 0.3;
  const FLICK_PX_PER_MS = 0.5;
  // A finger held still this long before lifting is no longer flicking.
  const FLICK_STALE_MS = 100;
  const SETTLE_MS = 200;

  let drag = null;
  let swallowClick = false;
  let closeTimer = null;

  function setOffset(px, transition) {
    sheet.style.transition = transition;
    sheet.style.transform = px === null ? '' : `translateY(${px}px)`;
  }

  function onPointerDown(e) {
    swallowClick = false;
    if (e.button !== 0 || !e.isPrimary) return;
    drag = { id: e.pointerId, startY: e.clientY, lastY: e.clientY, lastT: e.timeStamp, speed: 0, moving: false };
  }

  function onPointerMove(e) {
    if (!drag || e.pointerId !== drag.id) return;
    const offset = e.clientY - drag.startY;
    if (!drag.moving) {
      if (offset < SLOP_PX) return;
      drag.moving = true;
      sheet.setPointerCapture(e.pointerId);
    }
    const elapsed = e.timeStamp - drag.lastT;
    if (elapsed > 0) drag.speed = (e.clientY - drag.lastY) / elapsed;
    drag.lastY = e.clientY;
    drag.lastT = e.timeStamp;
    setOffset(Math.max(0, offset), 'none');
  }

  function onPointerUp(e) {
    if (!drag || e.pointerId !== drag.id) return;
    const { moving, startY, lastT } = drag;
    const speed = e.timeStamp - lastT < FLICK_STALE_MS ? drag.speed : 0;
    drag = null;
    if (!moving) return;
    swallowClick = e.type === 'pointerup';
    const offset = Math.max(0, e.clientY - startY);
    if (e.type === 'pointerup' && (offset > sheet.offsetHeight * CLOSE_FRACTION || speed > FLICK_PX_PER_MS)) {
      setOffset(sheet.offsetHeight, `transform ${SETTLE_MS}ms ease-in`);
      closeTimer = setTimeout(() => dialog.close(), SETTLE_MS);
    } else {
      setOffset(0, `transform ${SETTLE_MS}ms ease-out`);
    }
  }

  // A drag that ends over a row must not also choose it.
  function onClickCapture(e) {
    if (!swallowClick) return;
    swallowClick = false;
    e.preventDefault();
    e.stopPropagation();
  }

  function onClose() {
    clearTimeout(closeTimer);
    closeTimer = null;
    drag = null;
    swallowClick = false;
    setOffset(null, '');
  }

  sheet.addEventListener('pointerdown', onPointerDown);
  sheet.addEventListener('pointermove', onPointerMove);
  sheet.addEventListener('pointerup', onPointerUp);
  sheet.addEventListener('pointercancel', onPointerUp);
  sheet.addEventListener('click', onClickCapture, true);
  dialog.addEventListener('close', onClose);
  window.matchMedia(WIDE_QUERY).addEventListener('change', (e) => {
    if (e.matches) dialog.close();
  });
};
