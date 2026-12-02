/**
 * ADR-013 stage 13.2: the shared zoom/pan behavior every chart type gets for
 * free by wrapping its content in the transformed <g> this hook drives.
 * Deliberately a whole-content viewport transform (scale + translate applied
 * to everything - axes included) rather than a D3-style domain-rescaling
 * zoom: the latter would need each chart type to recompute its own scales
 * live, which is real added complexity for a canvas where the user already
 * has an equivalent "zoom the whole thing" gesture on the outer xyflow
 * canvas itself - this mirrors that same mental model at the chart level
 * instead of introducing a second, different one.
 */

import {
  useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent, type WheelEvent as ReactWheelEvent,
} from "react";
import { clientToLocal, screenScale, type ScreenScale } from "./screenToLocal";

export interface ZoomState {
  scale: number;
  x: number;
  y: number;
}

const IDENTITY: ZoomState = { scale: 1, x: 0, y: 0 };
const MIN_SCALE = 1;
const MAX_SCALE = 6;
const WHEEL_ZOOM_FACTOR = 1.15;
const KEY_ZOOM_FACTOR = 1.25;
/** Arrow-key pan step, as a fraction of the chart's visible size. */
const KEY_PAN_FRACTION = 0.1;

/** Keys the focused chart itself handles (advertised via aria-keyshortcuts). */
export const ZOOM_PANE_KEYSHORTCUTS = "Home 0 + - ArrowLeft ArrowRight ArrowUp ArrowDown";

function zoomAbout(prev: ZoomState, factor: number, pointX: number, pointY: number): ZoomState {
  const nextScale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, prev.scale * factor));
  if (nextScale === prev.scale) return prev;
  // Keep the point under the cursor fixed across the zoom step: that
  // point's position in un-scaled content space must be identical
  // before and after, so solve for the new translate from that.
  const contentX = (pointX - prev.x) / prev.scale;
  const contentY = (pointY - prev.y) / prev.scale;
  if (nextScale === MIN_SCALE) return IDENTITY;
  return { scale: nextScale, x: pointX - contentX * nextScale, y: pointY - contentY * nextScale };
}

interface DragState {
  pointerId: number;
  startX: number;
  startY: number;
  originX: number;
  originY: number;
  /** Outer canvas zoom at drag start: screen deltas / scale = local units. */
  scale: ScreenScale;
}

export interface ZoomPaneHandlers {
  onWheel: (event: ReactWheelEvent<SVGSVGElement>) => void;
  onPointerDown: (event: ReactPointerEvent<SVGSVGElement>) => void;
  onPointerMove: (event: ReactPointerEvent<SVGSVGElement>) => void;
  onPointerUp: (event: ReactPointerEvent<SVGSVGElement>) => void;
  onPointerCancel: (event: ReactPointerEvent<SVGSVGElement>) => void;
  onKeyDown: (event: ReactKeyboardEvent<SVGSVGElement>) => void;
}

export interface ZoomPane {
  zoom: ZoomState;
  isZoomed: boolean;
  handlers: ZoomPaneHandlers;
  reset: () => void;
}

export function useZoomPane(interactive = true, activate: () => void = () => {}): ZoomPane {
  const [zoom, setZoom] = useState<ZoomState>(IDENTITY);
  const dragRef = useRef<DragState | null>(null);
  useEffect(() => {
    if (!interactive) dragRef.current = null;
  }, [interactive]);

  const onWheel = (event: ReactWheelEvent<SVGSVGElement>) => {
    if (!interactive && !event.ctrlKey) return;
    event.preventDefault();
    event.stopPropagation();
    if (!interactive) activate();
    // SVG-local, not screen, pixels: the outer canvas may be zoomed (#1219).
    const pointer = clientToLocal(event.currentTarget, event.clientX, event.clientY);
    const factor = event.deltaY < 0 ? WHEEL_ZOOM_FACTOR : 1 / WHEEL_ZOOM_FACTOR;
    setZoom((prev) => zoomAbout(prev, factor, pointer.x, pointer.y));
  };

  const onPointerDown = (event: ReactPointerEvent<SVGSVGElement>) => {
    if (zoom.scale <= MIN_SCALE) return;
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originX: zoom.x,
      originY: zoom.y,
      scale: screenScale(event.currentTarget),
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const onPointerMove = (event: ReactPointerEvent<SVGSVGElement>) => {
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    setZoom((prev) => ({
      ...prev,
      x: drag.originX + (event.clientX - drag.startX) / drag.scale.x,
      y: drag.originY + (event.clientY - drag.startY) / drag.scale.y,
    }));
  };

  const endDrag = (event: ReactPointerEvent<SVGSVGElement>) => {
    if (dragRef.current?.pointerId === event.pointerId) dragRef.current = null;
  };

  const reset = () => {
    dragRef.current = null;
    setZoom(IDENTITY);
  };

  // Keyboard parity with the analysis pane (#1218): only for keys sent to
  // the focused chart itself, so focusable marks inside it (composite facet
  // selection) and text fields keep their own keys, and a handled key never
  // reaches the outer canvas. Tab still leaves the chart as usual.
  const onKeyDown = (event: ReactKeyboardEvent<SVGSVGElement>) => {
    if (event.target !== event.currentTarget || event.nativeEvent.isComposing || event.keyCode === 229 ||
        event.ctrlKey || event.metaKey || event.altKey) return;
    const element = event.currentTarget;
    // Flex layout can change the visible viewport without changing the
    // declared attributes; use the same local units as pointer navigation.
    const width = element.clientWidth || Number.parseFloat(element.getAttribute("width") ?? "") || 0;
    const height = element.clientHeight || Number.parseFloat(element.getAttribute("height") ?? "") || 0;
    const key = event.key;
    let next: ((prev: ZoomState) => ZoomState) | null = null;
    if (key === "Home" || key === "0") next = () => IDENTITY;
    else if (key === "+" || key === "=") next = (prev) => zoomAbout(prev, KEY_ZOOM_FACTOR, width / 2, height / 2);
    else if (key === "-" || key === "_") next = (prev) => zoomAbout(prev, 1 / KEY_ZOOM_FACTOR, width / 2, height / 2);
    else if (!event.shiftKey && zoom.scale > MIN_SCALE) {
      const step: Record<string, [number, number]> = {
        ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1],
      };
      const direction = step[key];
      if (direction) next = (prev) => ({
        ...prev,
        x: prev.x + direction[0] * width * KEY_PAN_FRACTION,
        y: prev.y + direction[1] * height * KEY_PAN_FRACTION,
      });
    }
    if (!next) return;
    event.preventDefault();
    event.stopPropagation();
    dragRef.current = null;
    if (!interactive) activate();
    setZoom(next);
  };

  return {
    zoom,
    isZoomed: zoom.scale !== IDENTITY.scale || zoom.x !== IDENTITY.x || zoom.y !== IDENTITY.y,
    handlers: { onWheel, onPointerDown, onPointerMove, onPointerUp: endDrag, onPointerCancel: endDrag, onKeyDown },
    reset,
  };
}
