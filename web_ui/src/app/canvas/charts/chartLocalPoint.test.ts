import { describe, expect, it } from "vitest";
import { svgLocalPoint } from "./chartLocalPoint";

function svgWithMatrix(matrix: { a: number; b: number; c: number; d: number; e: number; f: number } | null) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  Object.defineProperty(svg, "getScreenCTM", { value: () => matrix });
  return svg;
}

describe("svgLocalPoint", () => {
  it.each([0.5, 1, 2])("inverts translated canvas scale %s", scale => {
    const svg = svgWithMatrix({ a: scale, b: 0, c: 0, d: scale, e: 40, f: 20 });
    expect(svgLocalPoint(svg, 40 + 100 * scale, 20 + 80 * scale)).toEqual({ x: 100, y: 80 });
  });

  it("inverts the complete affine transform, not just its scale", () => {
    const svg = svgWithMatrix({ a: 0, b: 2, c: -3, d: 0, e: 50, f: 100 });
    expect(svgLocalPoint(svg, 20, 140)).toEqual({ x: 20, y: 10 });
  });

  it("rejects unavailable, singular and non-finite geometry", () => {
    expect(svgLocalPoint(svgWithMatrix(null), 10, 20)).toBeNull();
    expect(svgLocalPoint(svgWithMatrix({ a: 0, b: 0, c: 0, d: 0, e: 0, f: 0 }), 10, 20)).toBeNull();
    expect(svgLocalPoint(svgWithMatrix({ a: 1, b: 0, c: 0, d: 1, e: NaN, f: 0 }), 10, 20)).toBeNull();
    expect(svgLocalPoint(svgWithMatrix({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }), Infinity, 20)).toBeNull();
  });
});
