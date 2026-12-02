import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ChartRenderer from "./ChartRenderer";
import type { ChartDataRow } from "../../../lib/bridge-core/generated/scene-state";
import type { ChartAnalysis } from "../chartSpec";

// Same measured-size contract as ChartRenderer.test: react-svg draws nothing
// until the ResizeObserver reports a real content rectangle.
const originalResizeObserver = globalThis.ResizeObserver;
beforeEach(() => {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({
    width: 600, height: 400, top: 0, left: 0, right: 600, bottom: 400,
    x: 0, y: 0, toJSON: () => ({}),
  });
  class Observer {
    constructor(private callback: ResizeObserverCallback) {}
    observe(target: Element) {
      this.callback([{ target, contentRect: target.getBoundingClientRect() } as ResizeObserverEntry],
        this as unknown as ResizeObserver);
    }
    disconnect() {}
    unobserve() {}
  }
  globalThis.ResizeObserver = Observer as unknown as typeof ResizeObserver;
});
afterEach(() => {
  globalThis.ResizeObserver = originalResizeObserver;
  vi.restoreAllMocks();
});

const scatter: ChartDataRow = {
  type: "scatter", title: "Calibration", xAxis: "Concentration", yAxis: "Response",
  xValues: [1, 10, 100], values: [2, 4, 8],
  xScale: "log10", yScale: "linear", xUnit: "mg/L", yUnit: "mV",
};
const plotData: Record<string, ChartDataRow> = {
  line: { type: "line", title: "Trend", labels: ["a", "b", "c"], values: [2, 3, 4] },
  scatter,
  histogram: { type: "histogram", title: "Histogram", values: [1, 2, 2, 3, 5], bins: 3 },
  boxplot: { type: "boxplot", title: "Boxplot", groups: [
    { label: "Control", values: [1, 2, 3, 4] },
    { label: "Drug", values: [2, 3, 4, 5] },
  ] },
};

function svgFor(container: HTMLElement): SVGSVGElement {
  const svg = container.querySelector(".chart-canvas-svg");
  expect(svg).not.toBeNull();
  return svg as SVGSVGElement;
}
function openTools() {
  fireEvent.click(screen.getByRole("button", { name: "Chart tools" }));
}

describe("analysis interactions on numerical charts", () => {
  it.each(["line", "scatter", "histogram", "boxplot"])(
    "%s starts with unchanged marks and offers keyboard/mouse tools", (type) => {
      const original = JSON.stringify(plotData[type]);
      const { container } = render(<ChartRenderer chartType={type} chartData={plotData[type]} />);
      expect(svgFor(container).querySelector("g[transform*='scale(']")).toBeNull();
      expect(svgFor(container).querySelectorAll("rect, path, circle").length).toBeGreaterThan(0);
      expect(screen.getByRole("button", { name: "Chart tools" })).toBeInTheDocument();
      expect(container.querySelector(".chart-analysis-toolbar-row .chart-analysis-status")).not.toBeNull();
      expect(container.querySelector(".chart-canvas-wrapper > .chart-analysis-status")).toBeNull();
      expect(JSON.stringify(plotData[type])).toBe(original);
    },
  );

  it("puts the keyboard hint in a kit Kbd row inside the tools tooltip, never over the plot", () => {
    const { container } = render(<ChartRenderer chartType="scatter" chartData={scatter} />);
    fireEvent.focus(screen.getByRole("button", { name: "Chart tools" }));
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip.querySelector(".gl-kbd")).not.toBeNull();
    expect(tooltip).toHaveTextContent("Home");
    expect(container.querySelector(".chart-analysis-status")).toHaveTextContent("");
  });

  it("reads out mouse cursor x/y with unrounded numbers and physical units", () => {
    const { container } = render(<ChartRenderer chartType="scatter" chartData={scatter} />);
    fireEvent.pointerMove(svgFor(container), { pointerId: 1, clientX: 260, clientY: 200 });
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("X:");
    expect(status).toHaveTextContent("Y:");
    expect(status).toHaveTextContent("mg/L");
    expect(status).toHaveTextContent("mV");
    expect(status).not.toHaveTextContent("NaN");
    expect(container.querySelectorAll(".chart-analysis-crosshair")).toHaveLength(2);
  });

  it("maps the pointer to the same data point at any outer canvas zoom (#1219)", () => {
    const { container } = render(<ChartRenderer chartType="scatter" chartData={scatter} />);
    const svg = svgFor(container);
    const width = Number(svg.getAttribute("width"));
    const height = Number(svg.getAttribute("height"));
    expect(width).toBeGreaterThan(0);
    const readouts: (string | null)[] = [];
    for (const zoom of [1, 0.5, 2]) {
      vi.spyOn(svg, "getBoundingClientRect").mockReturnValue({
        left: 10, top: 20, width: width * zoom, height: height * zoom,
        right: 10 + width * zoom, bottom: 20 + height * zoom, x: 10, y: 20, toJSON: () => ({}),
      } as DOMRect);
      fireEvent.pointerMove(svg, { pointerId: 1, clientX: 10 + 260 * zoom, clientY: 20 + 150 * zoom });
      readouts.push(screen.getByRole("status").textContent);
    }
    expect(readouts[0]).toMatch(/X: .* Y: /);
    expect(new Set(readouts).size).toBe(1);
  });

  it.each([0.5, 1, 2])("maps crosshair, annotations and zoom consistently at canvas scale %s", (scale) => {
    const save = vi.fn();
    const { container } = render(<ChartRenderer chartType="scatter" chartData={scatter} onAnalysisChange={save} />);
    const svg = svgFor(container);
    let currentScale = 1;
    vi.spyOn(svg, "getBoundingClientRect").mockImplementation(() => {
      const width = Number(svg.getAttribute("width")) * currentScale;
      const height = Number(svg.getAttribute("height")) * currentScale;
      return { left: 40, top: 20, width, height, right: 40 + width, bottom: 20 + height,
        x: 40, y: 20, toJSON: () => ({}) } as DOMRect;
    });
    const at = (x: number, y: number) => ({
      clientX: 40 + x * currentScale, clientY: 20 + y * currentScale,
    });
    const marker = () => svg.querySelector('.chart-scientific-point[data-index="1"] circle');
    const markerPosition = () => {
      const circle = marker();
      expect(circle).not.toBeNull();
      // Marks use plot-local coordinates inside a translated SVG group.
      // Include the actual rendered translation to get root-SVG coordinates.
      const translation = circle!.closest(".chart-scientific-marks")!.getAttribute("transform")!;
      const match = translation.match(/^translate\(([-\d.]+)[ ,]+([-\d.]+)\)$/);
      expect(match).not.toBeNull();
      return {
        x: Number(match![1]) + Number(circle!.getAttribute("cx")),
        y: Number(match![2]) + Number(circle!.getAttribute("cy")),
      };
    };
    const cursor = () => screen.getByRole("status").textContent;
    const point = markerPosition();
    fireEvent.pointerMove(svg, { pointerId: 1, ...at(point.x, point.y) });
    const expectedCursor = cursor();
    expect(expectedCursor).toBe("X: 10 mg/L · Y: 4 mV");
    currentScale = scale;
    fireEvent.pointerMove(svg, { pointerId: 1, ...at(point.x, point.y) });
    expect(cursor()).toBe(expectedCursor);

    openTools();
    fireEvent.click(screen.getByRole("button", { name: "Text label" }));
    // Pointer placement uses the separate controlled label field, not the
    // text field in the precise-coordinate submit form.
    fireEvent.change(screen.getByLabelText("Annotation label"), { target: { value: "Point" } });
    const labelPoint = markerPosition(); // Opening tools changes the plot height.
    currentScale = 1;
    fireEvent.pointerDown(svg, { button: 0, pointerId: 1, ...at(labelPoint.x, labelPoint.y) });
    expect(save).toHaveBeenCalledTimes(1);
    const first = save.mock.calls[0][0] as ChartAnalysis;
    expect(first.annotations[0]).toMatchObject({ kind: "label", text: "Point" });
    expect(first.annotations[0]).toMatchObject({ x: expect.closeTo(10, 8), y: expect.closeTo(4, 8) });
    currentScale = scale;
    fireEvent.pointerDown(svg, { button: 0, pointerId: 1, ...at(labelPoint.x, labelPoint.y) });
    expect(save).toHaveBeenCalledTimes(2);
    const second = save.mock.calls[1][0] as ChartAnalysis;
    expect(second.annotations).toHaveLength(2);
    expect(second.annotations[1]).toMatchObject({
      kind: "label", text: "Point", x: expect.closeTo(10, 8), y: expect.closeTo(4, 8),
    });

    fireEvent.click(screen.getByRole("button", { name: "Box zoom" }));
    const mark = () => markerPosition().x;
    const zoom = () => {
      fireEvent.pointerDown(svg, { button: 0, pointerId: 1, ...at(100, 60) });
      fireEvent.pointerMove(svg, { pointerId: 1, ...at(450, 140) });
      fireEvent.pointerUp(svg, { pointerId: 1, ...at(450, 140) });
    };
    currentScale = 1;
    const original = mark();
    zoom();
    const expectedMark = mark();
    expect(expectedMark).not.toBeCloseTo(original, 8);
    fireEvent.click(screen.getByRole("button", { name: "Reset view" }));
    expect(mark()).toBeCloseTo(original, 8);
    currentScale = scale;
    zoom();
    expect(mark()).toBeCloseTo(expectedMark, 8);
  });

  it("box zoom changes data-space marks (not SVG scale), pans, and resets with one click", () => {
    const { container } = render(<ChartRenderer chartType="scatter" chartData={scatter} />);
    const svg = svgFor(container);
    const initialX = svg.querySelector(".chart-scientific-point circle")?.getAttribute("cx");
    openTools();
    fireEvent.click(screen.getByRole("button", { name: "Box zoom" }));
    fireEvent.pointerDown(svg, { button: 0, pointerId: 1, clientX: 100, clientY: 80 });
    fireEvent.pointerMove(svg, { pointerId: 1, clientX: 450, clientY: 300 });
    expect(svg.querySelector(".chart-analysis-annotations rect")).not.toBeNull();
    fireEvent.pointerUp(svg, { pointerId: 1, clientX: 450, clientY: 300 });
    expect(svg.querySelector(".chart-analysis-annotations rect")).toBeNull();
    expect(svg.querySelector(".chart-scientific-point circle")?.getAttribute("cx")).not.toBe(initialX);
    expect(screen.getByRole("button", { name: "Reset view" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Reset view" }));
    expect(svg.querySelector(".chart-scientific-point circle")?.getAttribute("cx")).toBe(initialX);
    expect(screen.getByRole("button", { name: "Reset view" })).toBeDisabled();
  });

  it("supports keyboard pan, zoom, reset, and cursor movement without a mouse", () => {
    const { container } = render(<ChartRenderer chartType="scatter" chartData={scatter} />);
    const svg = svgFor(container);
    fireEvent.keyDown(svg, { key: "=" });
    expect(screen.getByRole("button", { name: "Reset view" })).toBeInTheDocument();
    fireEvent.keyDown(svg, { key: "ArrowRight" });
    fireEvent.keyDown(svg, { key: "ArrowUp", shiftKey: true });
    expect(screen.getByRole("status")).toHaveTextContent("mg/L");
    fireEvent.keyDown(svg, { key: "Home" });
    expect(screen.getByRole("button", { name: "Reset view" })).toBeDisabled();
  });

  it("saves a label, an arrow and shaded x/y regions using keyboard-accessible forms", async () => {
    const saved: ChartAnalysis[] = [];
    const onAnalysisChange = vi.fn(async (analysis: ChartAnalysis) => { saved.push(analysis); });
    const { container, rerender } = render(<ChartRenderer chartType="scatter" chartData={scatter}
      onAnalysisChange={onAnalysisChange} />);
    openTools();
    fireEvent.click(screen.getByRole("button", { name: "Text label" }));
    fireEvent.change(screen.getByLabelText("Annotation text"), { target: { value: "Exact threshold" } });
    fireEvent.click(screen.getByRole("button", { name: "Add annotation" }));
    await waitFor(() => expect(onAnalysisChange).toHaveBeenCalledTimes(1));
    expect(saved[0].annotations[0]).toMatchObject({ kind: "label", text: "Exact threshold" });
    expect(container.querySelector(".chart-analysis-label")).toHaveTextContent("Exact threshold");

    fireEvent.click(screen.getByRole("button", { name: "Arrow" }));
    fireEvent.click(screen.getByRole("button", { name: "Add annotation" }));
    fireEvent.click(screen.getByRole("button", { name: "Shade X" }));
    fireEvent.click(screen.getByRole("button", { name: "Add annotation" }));
    fireEvent.click(screen.getByRole("button", { name: "Shade Y" }));
    fireEvent.click(screen.getByRole("button", { name: "Add annotation" }));
    await waitFor(() => expect(onAnalysisChange).toHaveBeenCalledTimes(4));
    expect(saved[3].annotations.map((item) => item.kind)).toEqual(["label", "arrow", "region", "region"]);
    expect(saved[3].annotations.slice(2).map((item) => item.kind === "region" && item.axis))
      .toEqual(["x", "y"]);

    // A server scene snapshot/reload can rehydrate the saved metadata; undo
    // publishes an older snapshot with no overlay, which removes the artists.
    const edited = { ...scatter, analysis: saved[3] };
    rerender(<ChartRenderer chartType="scatter" chartData={edited} onAnalysisChange={onAnalysisChange} />);
    expect(container.querySelectorAll(".chart-analysis-region")).toHaveLength(2);
    rerender(<ChartRenderer chartType="scatter" chartData={{ ...scatter }}
      onAnalysisChange={onAnalysisChange} />);
    expect(container.querySelectorAll(".chart-analysis-region")).toHaveLength(0);
  });

  it("locks the exact current axes and permits precise ranges by keyboard", async () => {
    const onAnalysisChange = vi.fn().mockResolvedValue(undefined);
    const { container } = render(<ChartRenderer chartType="scatter" chartData={scatter}
      onAnalysisChange={onAnalysisChange} />);
    openTools();
    fireEvent.change(screen.getByLabelText("X minimum"), { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("X maximum"), { target: { value: "10" } });
    fireEvent.change(screen.getByLabelText("Y minimum"), { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("Y maximum"), { target: { value: "5" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply ranges" }));
    fireEvent.click(screen.getByRole("button", { name: "Lock X range" }));
    await waitFor(() => expect(onAnalysisChange).toHaveBeenCalledTimes(1));
    const locked = onAnalysisChange.mock.calls[0][0] as ChartAnalysis;
    expect(locked.lockX).toBe(true);
    expect(locked.xRange).toEqual([1, 10]);
    const before = svgFor(container).querySelector(".chart-scientific-point circle")?.getAttribute("cx");
    fireEvent.wheel(svgFor(container), { deltaY: -100, clientX: 270, clientY: 150 });
    expect(svgFor(container).querySelector(".chart-scientific-point circle")?.getAttribute("cx")).toBe(before);
  });
});

it("shows and removes a persisted OLS confidence layer without changing observations", () => {
  const input: ChartDataRow = { ...scatter, xScale: "linear", xValues: [0, 1, 2, 3, 4],
    values: [1, 3, 2, 5, 4] };
  const original = JSON.stringify(input);
  const save = vi.fn();
  const { container } = render(<ChartRenderer chartType="scatter" chartData={input} onAnalysisChange={save} />);
  openTools();
  const toggle = screen.getByRole("button", { name: "Linear fit (95% CI)" });
  fireEvent.click(toggle);
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({ regression: "ols95" }));
  expect(container.querySelectorAll(".chart-regression-band")).toHaveLength(1);
  expect(container.querySelectorAll(".chart-regression-line")).toHaveLength(1);
  expect(container.querySelectorAll(".chart-scientific-point")).toHaveLength(5);
  expect(screen.getByText(/^Unweighted OLS.*R²=0\.640/)).toBeInTheDocument();
  fireEvent.click(toggle);
  expect(save).toHaveBeenLastCalledWith({ lockX: false, lockY: false, annotations: [] });
  expect(container.querySelector(".chart-regression-band")).toBeNull();
  expect(JSON.stringify(input)).toBe(original);
});

it("renders a raincloud density and every original observation, and restores the boxplot", () => {
  const input = plotData.boxplot;
  const save = vi.fn();
  const { container } = render(<ChartRenderer chartType="boxplot" chartData={input} onAnalysisChange={save} />);
  openTools();
  const toggle = screen.getByRole("button", { name: "Raincloud distribution" });
  fireEvent.click(toggle);
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({ distribution: "raincloud" }));
  expect(container.querySelectorAll(".chart-raincloud-density")).toHaveLength(2);
  expect(container.querySelectorAll(".chart-raincloud-observation")).toHaveLength(8);
  fireEvent.click(toggle);
  expect(container.querySelector(".chart-raincloud-density")).toBeNull();
  expect(container.querySelector(".chart-raincloud-observation")).toBeNull();
});

it("toggles the full-resolution single-series hexbin density renderer", () => {
  const original = JSON.stringify(scatter);
  const spec: ChartDataRow = { ...scatter, xScale: "linear" };
  const save = vi.fn();
  const { container } = render(<ChartRenderer chartType="scatter" chartData={spec} onAnalysisChange={save} />);
  openTools();
  fireEvent.click(screen.getByRole("button", { name: "Hexbin density" }));
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({ density: "hexbin" }));
  expect(container.querySelectorAll(".chart-hexbin-cell").length).toBeGreaterThan(0);
  expect(container.querySelectorAll(".chart-scientific-point")).toHaveLength(0);
  fireEvent.click(screen.getByRole("button", { name: "Hexbin density" }));
  expect(container.querySelector(".chart-hexbin-cell")).toBeNull();
  expect(container.querySelectorAll(".chart-scientific-point")).toHaveLength(3);
  expect(JSON.stringify(scatter)).toBe(original);
});

it.each([
  { xValues: [0, 10], values: [0, 10], visible: 0 },
  { xValues: [4.5, 0, 10, 5.5], values: [2, 0, 10, 8], visible: 2 },
])("retains connected scientific line segments across the zoom boundary ($visible visible vertices)", ({ xValues, values, visible }) => {
  const { container } = render(<ChartRenderer chartType="line" chartData={{ type: "line", xValues, values }} />);
  openTools();
  fireEvent.change(screen.getByLabelText("X minimum"), { target: { value: "4" } });
  fireEvent.change(screen.getByLabelText("X maximum"), { target: { value: "6" } });
  fireEvent.change(screen.getByLabelText("Y minimum"), { target: { value: "0" } });
  fireEvent.change(screen.getByLabelText("Y maximum"), { target: { value: "10" } });
  fireEvent.click(screen.getByRole("button", { name: "Apply ranges" }));
  expect(screen.queryByRole("alert")).toBeNull();
  const path = container.querySelector(".chart-series-line");
  expect(path?.getAttribute("d")?.match(/\bL\b/g)).toHaveLength(xValues.length - 1);
  expect(path?.closest("g[clip-path]")).not.toBeNull();
  expect(container.querySelectorAll(".chart-scientific-point")).toHaveLength(visible);
});

it("keeps the full connected path while bounding dense line point glyphs", () => {
  const xValues = Array.from({ length: 2000 }, (_, i) => i);
  const { container } = render(<ChartRenderer chartType="line"
    chartData={{ type: "line", xValues, values: xValues.map(i => Math.sin(i / 10)) }} />);
  expect(container.querySelector(".chart-series-line")?.getAttribute("d")?.match(/\bL\b/g)).toHaveLength(1999);
  expect(container.querySelectorAll(".chart-scientific-point").length).toBeLessThanOrEqual(1200);
});

it.each([
  { button: "Linear fit (95% CI)", mode: { regression: "ols95" }, mark: ".chart-regression-band" },
  { button: "Hexbin density", mode: { density: "hexbin" }, mark: ".chart-hexbin-cell" },
])("applies unlocked and locked precise axis ranges with $button enabled", ({ button, mode, mark }) => {
  const spec: ChartDataRow = { ...scatter, xScale: "linear", xValues: [0, 1, 2, 3, 4], values: [1, 3, 2, 5, 4] };
  const save = vi.fn();
  const { container } = render(<ChartRenderer chartType="scatter" chartData={spec} onAnalysisChange={save} />);
  openTools();
  fireEvent.click(screen.getByRole("button", { name: button }));
  fireEvent.change(screen.getByLabelText("X minimum"), { target: { value: "0.5" } });
  fireEvent.change(screen.getByLabelText("X maximum"), { target: { value: "3.5" } });
  fireEvent.change(screen.getByLabelText("Y minimum"), { target: { value: "0" } });
  fireEvent.change(screen.getByLabelText("Y maximum"), { target: { value: "6" } });
  fireEvent.click(screen.getByRole("button", { name: "Apply ranges" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByRole("button", { name: "Reset view" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Lock X range" }));
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({ ...mode, lockX: true, xRange: [0.5, 3.5] }));
  fireEvent.change(screen.getByLabelText("X minimum"), { target: { value: "1" } });
  fireEvent.change(screen.getByLabelText("X maximum"), { target: { value: "3" } });
  fireEvent.click(screen.getByRole("button", { name: "Apply ranges" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({ ...mode, lockX: true, xRange: [1, 3] }));
  expect(container.querySelector(mark)).not.toBeNull();
});

it("omits unlocked optional axis ranges rather than persisting undefined properties", () => {
  const save = vi.fn();
  render(<ChartRenderer chartType="scatter" chartData={scatter} onAnalysisChange={save} />);
  openTools();
  fireEvent.click(screen.getByRole("button", { name: "Lock X range" }));
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({ lockX: true }));
  fireEvent.click(screen.getByRole("button", { name: "Unlock X" }));
  const unlockedX = save.mock.lastCall?.[0] as ChartAnalysis;
  expect(unlockedX.lockX).toBe(false);
  expect(unlockedX).not.toHaveProperty("xRange");
  fireEvent.click(screen.getByRole("button", { name: "Lock Y range" }));
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({ lockY: true }));
  fireEvent.click(screen.getByRole("button", { name: "Unlock Y" }));
  const unlockedY = save.mock.lastCall?.[0] as ChartAnalysis;
  expect(unlockedY.lockY).toBe(false);
  expect(unlockedY).not.toHaveProperty("yRange");
  expect(screen.queryByRole("alert")).toBeNull();
});
