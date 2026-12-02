/**
 * Charts render inside the zoomable React Flow canvas, so an element's
 * bounding rect (screen pixels) is its own layout size multiplied by the
 * outer canvas zoom. Pointer positions and drag deltas must be divided by
 * that factor before they are used as SVG-local or CSS-local units (#1219).
 */

export interface ScreenScale {
  x: number;
  y: number;
}

function layoutSize(element: Element): { width: number; height: number } {
  if (typeof HTMLElement !== "undefined" && element instanceof HTMLElement) {
    return { width: element.offsetWidth, height: element.offsetHeight };
  }
  // These outer SVGs have no viewBox: local units are actual viewport CSS
  // pixels, even when flex layout overrides their declared width or height.
  // Attributes are only a fallback before layout (including jsdom).
  const width = element.clientWidth || Number.parseFloat(element.getAttribute("width") ?? "") || 0;
  const height = element.clientHeight || Number.parseFloat(element.getAttribute("height") ?? "") || 0;
  return { width, height };
}

function ratio(screen: number, local: number): number {
  const value = screen / local;
  // Unmeasured, collapsed or singular geometry falls back to identity rather
  // than producing Infinity/NaN coordinates.
  return Number.isFinite(value) && value > 0 && local > 0 ? value : 1;
}

/** Screen pixels per local unit, per axis, for `element` right now. */
export function screenScale(element: Element, rect: DOMRect = element.getBoundingClientRect()): ScreenScale {
  const size = layoutSize(element);
  return { x: ratio(rect.width, size.width), y: ratio(rect.height, size.height) };
}

/** A client (viewport) position in `element`'s own local coordinates. */
export function clientToLocal(element: Element, clientX: number, clientY: number): { x: number; y: number } {
  const rect = element.getBoundingClientRect();
  const scale = screenScale(element, rect);
  return { x: (clientX - rect.left) / scale.x, y: (clientY - rect.top) / scale.y };
}
