import { afterEach, describe, expect, it, vi } from "vitest";
import { clientToLocal, screenScale } from "./screenToLocal";

function svgAt(width: number, height: number, rect: { left: number; top: number; width: number; height: number }) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  vi.spyOn(svg, "getBoundingClientRect").mockReturnValue({
    ...rect, right: rect.left + rect.width, bottom: rect.top + rect.height, x: rect.left, y: rect.top, toJSON: () => ({}),
  } as DOMRect);
  return svg;
}

afterEach(() => vi.restoreAllMocks());

describe("clientToLocal (#1219)", () => {
  it.each([0.5, 1, 2])("maps screen positions back to SVG-local pixels at outer zoom %s", (zoom) => {
    const svg = svgAt(300, 200, { left: 40, top: 10, width: 300 * zoom, height: 200 * zoom });
    expect(screenScale(svg)).toEqual({ x: zoom, y: zoom });
    // The SVG-local point (100, 50) appears at 40 + 100*zoom on screen.
    const local = clientToLocal(svg, 40 + 100 * zoom, 10 + 50 * zoom);
    expect(local.x).toBeCloseTo(100, 6);
    expect(local.y).toBeCloseTo(50, 6);
  });

  it("falls back to identity for unmeasured or collapsed geometry", () => {
    const unmeasured = svgAt(0, 0, { left: 5, top: 5, width: 0, height: 0 });
    expect(screenScale(unmeasured)).toEqual({ x: 1, y: 1 });
    expect(clientToLocal(unmeasured, 15, 25)).toEqual({ x: 10, y: 20 });
    const collapsed = svgAt(300, 200, { left: 0, top: 0, width: 0, height: 0 });
    expect(screenScale(collapsed)).toEqual({ x: 1, y: 1 });
  });

  it.each([0.5, 1, 2])("uses the actual CSS-constrained SVG viewport at outer zoom %s", (zoom) => {
    // Flex layout can shrink the outer SVG independently of its width/height
    // attributes. Without a viewBox, its children still use actual CSS pixels.
    const svg = svgAt(600, 400, { left: 40, top: 10, width: 300 * zoom, height: 150 * zoom });
    Object.defineProperties(svg, {
      clientWidth: { value: 300 },
      clientHeight: { value: 150 },
    });
    expect(screenScale(svg)).toEqual({ x: zoom, y: zoom });
    expect(clientToLocal(svg, 40 + 100 * zoom, 10 + 50 * zoom)).toEqual({ x: 100, y: 50 });
  });

  it("uses an HTML element's own layout size for overlay positioning", () => {
    const div = document.createElement("div");
    Object.defineProperty(div, "offsetWidth", { value: 400 });
    Object.defineProperty(div, "offsetHeight", { value: 300 });
    vi.spyOn(div, "getBoundingClientRect").mockReturnValue({
      left: 0, top: 0, width: 800, height: 600, right: 800, bottom: 600, x: 0, y: 0, toJSON: () => ({}),
    } as DOMRect);
    expect(clientToLocal(div, 200, 120)).toEqual({ x: 100, y: 60 });
  });
});
