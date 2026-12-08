// Drawing a bounding box on the map, with pointer events, so a mouse, a
// finger or a pen can draw. While drawing, one-finger and mouse drags draw
// instead of panning; pinching still zooms. Escape cancels.

import type { LngLat, Map as MapLibreMap } from 'maplibre-gl';

import type { BBox } from '../api/types';

const MIN_BOX_PX = 8; // a smaller drag is a tap, not a box

export interface DrawHandlers {
  /** The box being dragged, to show while drawing. */
  onDrag(a: LngLat, b: LngLat): void;
  /** A tap, or a drag that was interrupted: show the previous box again. */
  onReset(): void;
  /** A box was drawn. Drawing has ended. */
  onBox(bbox: BBox): void;
  /** Drawing ended, with or without a box. */
  onEnd(): void;
}

/** Starts drawing; returns a function that stops it without a box. */
export function startBoxDraw(map: MapLibreMap, h: DrawHandlers): () => void {
  const surface = map.getCanvasContainer();
  const mapEl = map.getContainer();
  let pointer: number | null = null;
  let start: { x: number; y: number; lngLat: LngLat } | null = null;

  const at = (e: PointerEvent) => {
    const r = surface.getBoundingClientRect();
    return map.unproject([e.clientX - r.left, e.clientY - r.top]);
  };
  const down = (e: PointerEvent) => {
    if (pointer !== null || (e.pointerType === 'mouse' && e.button !== 0)) return;
    pointer = e.pointerId;
    start = { x: e.clientX, y: e.clientY, lngLat: at(e) };
    surface.setPointerCapture(e.pointerId);
  };
  const move = (e: PointerEvent) => {
    if (e.pointerId === pointer && start) h.onDrag(start.lngLat, at(e));
  };
  const up = (e: PointerEvent) => {
    if (e.pointerId !== pointer || !start) return;
    pointer = null;
    if (Math.abs(e.clientX - start.x) < MIN_BOX_PX || Math.abs(e.clientY - start.y) < MIN_BOX_PX) {
      h.onReset(); // a tap: keep waiting for a drag
      return;
    }
    const a = start.lngLat, b = at(e);
    finish();
    h.onBox([Math.min(a.lng, b.lng), Math.min(a.lat, b.lat), Math.max(a.lng, b.lng), Math.max(a.lat, b.lat)]);
  };
  const cancel = (e: PointerEvent) => {
    if (e.pointerId === pointer) { pointer = null; h.onReset(); }
  };
  const key = (e: KeyboardEvent) => { if (e.key === 'Escape') stop(); };
  // A drag the browser took over, or whose capture was lost (another window,
  // a system gesture), is given up; the next drag draws. After a normal
  // pointerup the pointer is already forgotten, so these do nothing then.
  const listeners = [['pointerdown', down], ['pointermove', move], ['pointerup', up],
                     ['pointercancel', cancel], ['lostpointercapture', cancel]] as const;

  let done = false;
  function finish() {
    if (done) return;
    done = true;
    for (const [type, fn] of listeners) surface.removeEventListener(type, fn);
    document.removeEventListener('keydown', key);
    mapEl.classList.remove('drawing');
    // The page may be leaving, and the map already removed.
    try {
      map.getCanvas().style.cursor = '';
      map.dragPan.enable();
    } catch { /* nothing left to restore */ }
    h.onEnd();
  }
  function stop() {
    if (done) return;
    h.onReset();
    finish();
  }

  for (const [type, fn] of listeners) surface.addEventListener(type, fn);
  document.addEventListener('keydown', key);
  // While drawing, a finger drag draws the box (styles.css, .drawing).
  mapEl.classList.add('drawing');
  map.getCanvas().style.cursor = 'crosshair';
  map.dragPan.disable();
  return stop;
}
