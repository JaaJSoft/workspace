/**
 * The square cropper of every avatar dialog (profile, contact, group), on
 * Cropper.js 2. Needs vendor/cropper/cropper.js.
 *
 *   const cropper = await window.avatarCropper.create(img);  // a Cropper
 *   const { x, y, width, height } = window.avatarCropper.crop(cropper);
 *   cropper.destroy();
 *
 * The canvas takes the shape of the picture and the picture always covers it,
 * so a selection kept inside the canvas is inside the picture.
 */
(function () {
  'use strict';

  const MAX_HEIGHT = 400;
  const DEFAULT_COVERAGE = 0.8;
  const MIN_SIDE = 24;

  const RESIZE_HANDLES = ['n', 'e', 's', 'w', 'ne', 'nw', 'se', 'sw']
    .map((side) => `<cropper-handle action="${side}-resize" theme-color="#39f"></cropper-handle>`)
    .join('');

  const TEMPLATE = `
    <cropper-canvas background style="min-width: 0; min-height: 0; margin: 0 auto">
      <cropper-image scalable translatable></cropper-image>
      <cropper-shade hidden theme-color="rgba(0, 0, 0, 0.5)"></cropper-shade>
      <cropper-handle action="move" plain></cropper-handle>
      <cropper-selection aspect-ratio="1" movable resizable outlined precise>
        <cropper-grid bordered covered></cropper-grid>
        <cropper-crosshair centered></cropper-crosshair>
        <cropper-handle action="move" plain></cropper-handle>
        ${RESIZE_HANDLES}
      </cropper-selection>
    </cropper-canvas>`;

  const clamp = (value, min, max) => Math.min(Math.max(value, min), max);

  // Layout sizes, not getBoundingClientRect(): the dialog scales in while the
  // cropper is being set up.
  const sizeOf = (el) => ({ width: el.offsetWidth, height: el.offsetHeight });

  /** The transform closest to `matrix` that leaves no part of the canvas bare. */
  function coveringMatrix([scale, , , , x, y], picture, canvas) {
    const covering = Math.max(
      scale, canvas.width / picture.width, canvas.height / picture.height
    );
    // The transform's origin is the centre of the picture.
    const place = (offset, pictureSide, canvasSide) => {
      const centred = (canvasSide - pictureSide) / 2;
      const slack = Math.max(0, (covering * pictureSide - canvasSide) / 2);
      return clamp(offset, centred - slack, centred + slack);
    };
    return [
      covering, 0, 0, covering,
      place(x, picture.width, canvas.width),
      place(y, picture.height, canvas.height),
    ];
  }

  /** The square closest to a moved one that is inside the canvas. */
  function movedInside({ x, y, width, height }, canvas) {
    return {
      x: clamp(x, 0, Math.max(0, canvas.width - width)),
      y: clamp(y, 0, Math.max(0, canvas.height - height)),
      width,
      height,
    };
  }

  /**
   * How a handle ("ne-resize") resizes `rect`, along each axis: the coordinate
   * it leaves in place, and whether the square grows after it (1), before it
   * (-1) or on both sides (0). Null for any other action.
   */
  function resizeFrom(action, rect) {
    const [sides, verb] = String(action).split('-');
    if (verb !== 'resize') return null;
    const along = (start, length, before, after) => {
      if (sides.includes(before)) return { anchor: start + length, grows: -1 };
      if (sides.includes(after)) return { anchor: start, grows: 1 };
      return { anchor: start + length / 2, grows: 0 };
    };
    return {
      x: along(rect.x, rect.width, 'w', 'e'),
      y: along(rect.y, rect.height, 'n', 's'),
    };
  }

  /** The square closest to a resized one that is inside the canvas and can still be grabbed. */
  function resizedInside(rect, canvas, { x, y }) {
    const room = ({ anchor, grows }, length) => {
      if (grows === 0) return 2 * Math.min(anchor, length - anchor);
      return grows > 0 ? length - anchor : anchor;
    };
    // Cropper turns the square over once its handle crosses the opposite side.
    const crossed = ({ anchor, grows }, start, length) => (
      (grows > 0 && start < anchor - 0.5) || (grows < 0 && start + length > anchor + 0.5)
    );
    const most = Math.min(room(x, canvas.width), room(y, canvas.height));
    const wanted = crossed(x, rect.x, rect.width) || crossed(y, rect.y, rect.height)
      ? 0 : rect.width;
    const side = clamp(wanted, Math.min(MIN_SIDE, most), most);
    const start = ({ anchor, grows }) => anchor - (side * (1 - grows)) / 2;
    return { x: start(x), y: start(y), width: side, height: side };
  }

  /**
   * Cropper's own limits (max-inset, min-inset) refuse a step past the edge,
   * which leaves a fast drag short of it. These replace the step by the
   * furthest one allowed.
   */
  function keepInside(cropper) {
    const canvas = cropper.getCropperCanvas();
    const image = cropper.getCropperImage();
    const selection = cropper.getCropperSelection();
    let resize = null;

    canvas.addEventListener('actionstart', (event) => {
      const { action, relatedEvent } = event.detail;
      resize = resizeFrom(action, selection);
      // Past the window's edge Firefox names the document as the target of a
      // move, which Cropper does not expect: the capture keeps the element.
      relatedEvent.target.setPointerCapture(relatedEvent.pointerId);
    });
    canvas.addEventListener('actionend', () => { resize = null; });

    image.addEventListener('transform', (event) => {
      const { matrix } = event.detail;
      const allowed = coveringMatrix(matrix, sizeOf(image), sizeOf(canvas));
      if (allowed.every((value, i) => Math.abs(value - matrix[i]) < 1e-6)) return;
      event.preventDefault();
      image.$setTransform(allowed);
    });

    selection.addEventListener('change', (event) => {
      const wanted = event.detail;
      const allowed = resize
        ? resizedInside(wanted, sizeOf(canvas), resize)
        : movedInside(wanted, sizeOf(canvas));
      if (Object.keys(allowed).every((key) => Math.abs(allowed[key] - wanted[key]) < 1e-6)) return;
      event.preventDefault();
      selection.$change(allowed.x, allowed.y, allowed.width, allowed.height);
    });
  }

  /** Sizes the canvas to its container, the whole picture shown and `crop` selected. */
  function lay(cropper, crop) {
    const canvas = cropper.getCropperCanvas();
    const image = cropper.getCropperImage();
    const picture = sizeOf(image);
    const scale = Math.min(
      cropper.container.clientWidth / picture.width, MAX_HEIGHT / picture.height
    );
    canvas.style.width = `${Math.round(picture.width * scale)}px`;
    canvas.style.height = `${Math.round(picture.height * scale)}px`;
    // A scale of 0 is raised to the one that just covers the canvas.
    const [fitted, , , , x, y] = coveringMatrix([0, 0, 0, 0, 0, 0], picture, sizeOf(canvas));
    image.$setTransform([fitted, 0, 0, fitted, x, y]);
    cropper.getCropperSelection().$change(
      crop.x * fitted, crop.y * fitted, crop.width * fitted, crop.height * fitted
    );
  }

  /** Follows the container (a phone turned around); the zoom is reset, the crop kept. */
  function followContainer(cropper) {
    const canvas = cropper.getCropperCanvas();
    let laidFor = cropper.container.clientWidth;
    const observer = new ResizeObserver(() => {
      if (!canvas.isConnected) {
        observer.disconnect();
        return;
      }
      const { clientWidth } = cropper.container;
      // 0 while the dialog is closed.
      if (!clientWidth || clientWidth === laidFor) return;
      laidFor = clientWidth;
      lay(cropper, crop(cropper));
    });
    observer.observe(cropper.container);
  }

  /** Opens a cropper on an <img> with a source, in a dialog already open. */
  async function create(img) {
    await img.decode();
    const cropper = window.Cropper.createCropper(img, { template: TEMPLATE });
    try {
      await cropper.getCropperImage().$ready();
    } catch (error) {
      cropper.destroy();
      throw error;
    }
    const { width, height } = sizeOf(cropper.getCropperImage());
    const side = DEFAULT_COVERAGE * Math.min(width, height);
    keepInside(cropper);
    lay(cropper, { x: (width - side) / 2, y: (height - side) / 2, width: side, height: side });
    followContainer(cropper);
    return cropper;
  }

  /** The square selected, in whole pixels of the picture and always inside it. */
  function crop(cropper) {
    const picture = sizeOf(cropper.getCropperImage());
    const [scale, , , , x, y] = cropper.getCropperImage().$getTransform();
    const selection = cropper.getCropperSelection();
    const left = x + (picture.width - picture.width * scale) / 2;
    const top = y + (picture.height - picture.height * scale) / 2;
    const side = clamp(
      Math.round(selection.width / scale), 1, Math.min(picture.width, picture.height)
    );
    return {
      x: clamp(Math.round((selection.x - left) / scale), 0, picture.width - side),
      y: clamp(Math.round((selection.y - top) / scale), 0, picture.height - side),
      width: side,
      height: side,
    };
  }

  window.avatarCropper = { create, crop };
})();
