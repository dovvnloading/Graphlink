/** Screen-to-local coordinate conversion for charts nested in a CSS-scaled
 * graph canvas. SVG's screen CTM includes the outer canvas transform but not
 * the chart's inner marks group transform. Keep the latter in the zoom logic.
 */
type Point = { x: number; y: number };

export function svgLocalPoint(svg: SVGSVGElement, clientX: number, clientY: number): Point | null {
  if (!Number.isFinite(clientX) || !Number.isFinite(clientY)) return null;
  if (typeof svg.getScreenCTM === "function") {
    const matrix = svg.getScreenCTM();
    if (!matrix) return null;
    const { a, b, c, d, e, f } = matrix;
    const determinant = a * d - b * c;
    if (!Number.isFinite(determinant) || determinant === 0) return null;
    const dx = clientX - e;
    const dy = clientY - f;
    const x = (d * dx - c * dy) / determinant;
    const y = (a * dy - b * dx) / determinant;
    return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : null;
  }
  // Fallback for environments without the SVG geometry API (e.g. jsdom).
  // These charts have no viewBox; CSS layout units are their SVG units.
  const rect = svg.getBoundingClientRect();
  if (!(rect.width > 0 && rect.height > 0)) return null;
  const x = (clientX - rect.left) * (svg.clientWidth || rect.width) / rect.width;
  const y = (clientY - rect.top) * (svg.clientHeight || rect.height) / rect.height;
  return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : null;
}
