import { readFile } from "node:fs/promises";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { gotoApp } from "./helpers";
import { openTable, reopenSavedGraph } from "./table-workflow-helpers";

test.use({ viewport: { width: 1440, height: 1200 } });

async function launchPack(page: Page, name: string) {
  await page.locator('[data-overlay-trigger="plugins"]').click();
  const search = page.getByRole("searchbox", { name: "Search plugins" });
  await search.fill(name);
  await search.press("Enter");
  const node = page.locator(".react-flow__node-scientific").filter({
    has: page.locator(".node-heading-row").filter({ hasText: name }),
  });
  await expect(node).toBeAttached();
  await page.getByRole("button", { name: "Fit All" }).click();
  return node;
}

async function setGrants(page: Page, names: string[], enabled: boolean) {
  await page.locator('[data-overlay-trigger="settings"]').click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  const previousSection = await settings.locator(".settings-page").getAttribute("aria-label");
  await settings.getByRole("button", { name: "Plugins", exact: true }).click();
  for (const name of names) {
    const grant = settings.getByRole("switch", { name: `Granted: ${name}`, exact: true });
    if ((await grant.isChecked()) !== enabled) await grant.click();
    await expect(grant).toBeChecked({ checked: enabled });
  }
  if (previousSection && previousSection !== "Plugins") {
    await settings.getByRole("button", { name: previousSection, exact: true }).click();
    await expect(settings.locator(".settings-page")).toHaveAttribute("aria-label", previousSection);
  }
  await page.keyboard.press("Escape");
  await expect(settings).toBeHidden();
}

test("imports measurements, analyzes a connected column, and reopens the reproducible result", async ({ page }, testInfo) => {
  await gotoApp(page);
  await setGrants(page, ["Scientific Core", "Statistics"], true);

  const source = await launchPack(page, "Scientific Core");
  await source.getByRole("textbox", { name: "CSV measurements", exact: true }).fill("Station,Temperature (C)\n1,8\n2,10\n3,18");
  await source.getByRole("button", { name: "Run calculation" }).click();
  await expect(source.getByRole("table", { name: "Result table" })).toHaveCount(0);
  await source.getByText(/Tables · 3 rows/).click();
  await expect(source.getByRole("table", { name: "Result table" }).getByRole("row")).toHaveCount(4);
  await source.locator(".node-heading-row").click();
  const statistics = await launchPack(page, "Statistics");
  await statistics.getByRole("button", { name: "Import Observations from a connected result" }).click();
  await page.getByRole("listbox", { name: "Import Observations from a connected result", exact: true })
    .getByRole("option", { name: "Scientific Core · Temperature (C)", exact: true }).click();
  await expect(statistics.getByRole("textbox", { name: "Observations", exact: true })).toHaveValue("[8,10,18]");
  await statistics.getByRole("button", { name: "Run calculation" }).click();
  const latest = statistics.getByRole("region", { name: "Latest result" });
  const mean = latest.locator(".science-result-highlight strong");
  await expect(latest.locator(".science-result-highlight")).toContainText("Mean");
  await expect(mean).toHaveText("12");
  await expect(latest.locator("dl")).toHaveCount(0);
  await latest.getByText("Actions & exports").click();

  const downloadStarted = page.waitForEvent("download");
  await latest.getByRole("button", { name: "Export JSON" }).click();
  const download = await downloadStarted;
  expect(download.suggestedFilename()).toBe("statistics-describe.json");
  const exportPath = testInfo.outputPath(download.suggestedFilename());
  await download.saveAs(exportPath);
  const raw = await readFile(exportPath, "utf8");
  // Python's canonical float encoding is significant in the input hash.
  expect(raw).toMatch(/"observations"\s*:\s*\[\s*8\.0\s*,/);
  const result = JSON.parse(raw);
  expect(result).toMatchObject({
    inputs: { observations: [8, 10, 18] }, values: { count: 3, mean: 12 },
    provenance: { packId: "statistics", sources: {
      observations: { packId: "core", operationId: "numeric_csv", selector: ["column", 1],
        resultHash: expect.stringMatching(/^[a-f0-9]{64}$/) },
    } },
  });

  await statistics.locator(".node-heading-row").click();
  await page.keyboard.press("Control+z");
  await expect(latest).toHaveCount(0);
  await page.keyboard.press("Control+Shift+z");
  await expect(mean).toHaveText("12");

  await reopenSavedGraph(page);
  await expect(mean).toHaveText("12");
  await latest.getByText("Inputs and provenance", { exact: true }).click();
  // "Units used" has its own <pre>; the receipt lives in the provenance one.
  const provenance = latest.getByRole("region", { name: "Inputs and provenance" }).locator("pre");
  await expect(provenance).toContainText(result.provenance.resultHash);
  await expect(provenance).toContainText(result.provenance.sources.observations.resultHash);
});

test("reviews concurrent edits in two views and enforces grant changes on a connected source", async ({ page, context }) => {
  await gotoApp(page);
  await setGrants(page, ["Scientific Core", "Statistics"], true);
  const source = await launchPack(page, "Scientific Core");
  await source.getByRole("textbox", { name: "CSV measurements", exact: true }).fill("Reading\n1\n3");
  await source.getByRole("button", { name: "Run calculation" }).click();
  await source.getByText(/Tables · 2 rows/).click();
  await expect(source.getByRole("table")).toBeVisible();
  await source.locator(".node-heading-row").click();
  const stats = await launchPack(page, "Statistics");
  await stats.getByRole("button", { name: "Import Observations from a connected result" }).click();
  await page.getByRole("listbox", { name: "Import Observations from a connected result", exact: true })
    .getByRole("option", { name: "Scientific Core · Reading", exact: true }).click();
  await expect(stats.getByRole("textbox", { name: "Observations", exact: true })).toHaveValue("[1,3]");
  await stats.getByRole("button", { name: "Run calculation" }).click();
  const mean = stats.locator(".science-result-highlight strong");
  await expect(mean).toHaveText("2");

  await setGrants(page, ["Scientific Core"], false);
  await expect(source.getByRole("status")).toContainText("Enable Scientific Core");
  await expect(stats.getByRole("button", { name: "Run calculation" })).toBeDisabled();
  await expect(mean).toHaveText("2");
  await setGrants(page, ["Scientific Core"], true);
  await expect(stats.getByRole("button", { name: "Run calculation" })).toBeEnabled();

  const input = stats.getByRole("textbox", { name: "Observations", exact: true });
  await input.fill("[null]");
  await stats.getByRole("button", { name: "Run calculation" }).click();
  await expect(input).toBeFocused();
  await expect(input).toHaveAttribute("aria-invalid", "true");
  await input.fill("[9007199254740993, 2]");
  await stats.getByRole("button", { name: "Run calculation" }).click();
  await expect(stats.getByRole("alert")).toContainText("cannot be represented exactly");
  await expect(mean).toHaveText("2");
  await input.fill("[1e-999,2]");
  await stats.getByRole("button", { name: "Run calculation" }).click();
  await expect(stats.getByRole("alert")).toContainText("too small");
  await input.fill("[40,60]");

  // Zooming below the level-of-detail threshold unmounts the actual editor.
  await page.emulateMedia({ reducedMotion: "reduce" });
  const zoomOut = page.getByRole("button", { name: "Zoom Out" });
  for (let i = 0; i < 8 && await input.count(); i++) {
    await zoomOut.click();
  }
  await expect(input).toHaveCount(0);
  await page.getByRole("button", { name: "Fit All" }).click();
  await expect(input).toHaveValue("[40,60]");

  const second = await context.newPage();
  await second.goto("/");
  await expect(second.locator(".app-shell")).toHaveAttribute("data-connection-status", "open");
  const onboarding = second.getByRole("dialog").filter({ has: second.getByText(/welcome to graphlink/i) });
  if (await onboarding.isVisible()) await second.keyboard.press("Escape");
  await second.keyboard.press("Escape");
  await second.getByRole("button", { name: "Fit All" }).click();
  const other = second.locator(".react-flow__node-scientific").filter({ has: second.locator(".node-heading-row").filter({ hasText: "Statistics" }) });
  await other.getByRole("textbox", { name: "Observations", exact: true }).fill("[4,6]");
  await other.getByRole("button", { name: "Run calculation" }).click();
  await expect(mean).toHaveText("5");
  await expect(input).toHaveValue("[40,60]");
  await expect(stats.getByRole("button", { name: "Run calculation" })).toBeDisabled();
  await stats.getByRole("button", { name: "Keep my inputs" }).click();
  await stats.getByRole("button", { name: "Run calculation" }).click();
  await expect(mean).toHaveText("50");
  await expect(other.getByRole("textbox", { name: "Observations", exact: true })).toHaveValue("[40,60]");
});


// Exercise the real browser CTM and actual React Flow viewport controls. The
// dispatched events target the SVG even when a magnified chart is partly
// outside the viewport; native hit-testing is covered by manual desktop QA.
async function setChartCanvasScale(page: Page, svg: Locator, target: "below" | "at" | "above") {
  const scale = () => svg.evaluate(node => (node as SVGSVGElement).getScreenCTM()!.a);
  await page.getByRole("button", { name: "Reset zoom to 100%", exact: true }).click();
  await expect.poll(scale).toBeCloseTo(1, 5);
  if (target !== "at") {
    await page.getByRole("button", { name: target === "below" ? "Zoom Out" : "Zoom In", exact: true }).click();
    if (target === "below") await expect.poll(scale).toBeLessThan(0.99);
    else await expect.poll(scale).toBeGreaterThan(1.01);
  }
  await expect(svg).toBeAttached();
}

test("legacy chart wheel anchors and keyboard controls stay scoped to the chart", async ({ page }, testInfo) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  const source = await openTable(page);
  await source.getByRole("button", { name: "Group by", exact: true }).click();
  await page.getByRole("listbox", { name: "Group by", exact: true })
    .getByRole("option", { name: "Team", exact: true }).click();
  await source.getByRole("button", { name: "Sum column", exact: true }).click();
  await page.getByRole("listbox", { name: "Sum column", exact: true })
    .getByRole("option", { name: "Hours", exact: true }).click();
  await source.getByRole("button", { name: "Create chart", exact: true }).click();
  const chart = page.locator(".react-flow__node-chart");
  await expect(chart).toBeAttached();
  await page.getByRole("button", { name: "Fit All" }).click();
  const svg = chart.locator(".chart-canvas-svg");
  await expect(svg).toBeAttached();
  const group = svg.locator(":scope > g").first();
  for (const scale of ["below", "at", "above"] as const) {
    await setChartCanvasScale(page, svg, scale);
    // Activate the chart via its focus contract first. React Flow owns wheel
    // events outside the active chart, and its native listener can consume
    // Ctrl+wheel before React's delegated chart handler sees the event.
    await svg.focus();
    await expect(svg).toBeFocused();
    await expect(svg).toHaveClass(/\bnowheel\b/);
    const anchor = await svg.evaluate(node => {
      const root = node as SVGSVGElement;
      const x = root.width.baseVal.value / 3;
      const y = root.height.baseVal.value / 3;
      const matrix = root.getScreenCTM()!;
      const screen = new DOMPoint(x, y).matrixTransform(matrix);
      const canvasTransform = [matrix.a, matrix.b, matrix.c, matrix.d, matrix.e, matrix.f];
      return { x, y, clientX: screen.x, clientY: screen.y, canvasTransform };
    });
    await svg.dispatchEvent("wheel", {
      clientX: anchor.clientX, clientY: anchor.clientY, deltaY: -100,
    });
    await expect.poll(async () => {
      const transform = (await group.getAttribute("transform"))!;
      return Number(transform.match(/scale\(([^)]+)\)/)![1]);
    }).toBeCloseTo(1.15, 8);
    const transform = (await group.getAttribute("transform"))!;
    const [x, y, z] = transform.match(/-?[\d.]+(?:e[+-]?\d+)?/gi)!.map(Number);
    // WheelEvent client coordinates can be rounded by the browser. Allow a
    // sub-pixel local anchor error, not a percentage of the data range.
    expect(Math.abs(x + z * anchor.x - anchor.x)).toBeLessThan(0.5);
    expect(Math.abs(y + z * anchor.y - anchor.y)).toBeLessThan(0.5);
    // The chart, not the outer React Flow viewport, must own this gesture.
    expect(await svg.evaluate(node => {
      const matrix = (node as SVGSVGElement).getScreenCTM()!;
      return [matrix.a, matrix.b, matrix.c, matrix.d, matrix.e, matrix.f];
    })).toEqual(anchor.canvasTransform);
    await chart.getByRole("button", { name: "Reset zoom", exact: true }).dispatchEvent("click");
    await expect(group).toHaveAttribute("transform", "translate(0 0) scale(1)");
  }

  for (const theme of ["Dark", "Light"] as const) {
    await page.locator('[data-overlay-trigger="settings"]').press("Enter");
    const settings = page.getByRole("dialog", { name: "Settings" });
    await settings.getByRole("button", { name: "General", exact: true }).press("Enter");
    await settings.getByRole("radiogroup", { name: "Theme", exact: true })
      .getByRole("radio", { name: theme, exact: true }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme.toLowerCase());
    await page.keyboard.press("Escape");
    await expect(settings).toBeHidden();
    await page.getByRole("button", { name: "Fit All" }).click();
    await svg.focus();
    await page.keyboard.press("Equal");
    await expect(group).toHaveAttribute("transform", /scale\(1\.25\)/);
    const zoomed = await group.getAttribute("transform");
    await page.keyboard.press("ArrowRight");
    await expect(group).not.toHaveAttribute("transform", zoomed!);
    await page.keyboard.press("Home");
    await expect(group).toHaveAttribute("transform", "translate(0 0) scale(1)");
    await page.keyboard.press("Escape");
    await expect(svg).toBeFocused();
    await expect(chart.locator(".chart-canvas-wrapper")).toHaveAttribute("data-interactive", "false");
    await expect(svg).toHaveCSS("outline-width", "2px");
    const screenshot = testInfo.outputPath("reviewed-import-chart-keyboard-" + theme.toLowerCase() + ".png");
    await chart.screenshot({ path: screenshot });
    await testInfo.attach("Chart keyboard focus (" + theme + ")", { path: screenshot, contentType: "image/png" });
    await page.keyboard.press("Tab");
    await expect(svg).not.toBeFocused();
    await expect.poll(() => page.evaluate(() => document.activeElement?.tagName)).not.toBe("BODY");
  }
});

test("scientific cursor and pointer annotation agree with a rendered observation at non-default canvas zoom", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await gotoApp(page);
  await setGrants(page, ["Scientific Core", "Chemistry"], true);
  const chemistry = await launchPack(page, "Chemistry");
  await chemistry.getByRole("button", { name: "Operation", exact: true }).click();
  await page.getByRole("listbox", { name: "Operation", exact: true })
    .getByRole("option", { name: "Convert transmission to absorbance", exact: true }).click();
  await chemistry.getByRole("textbox", { name: /^Wavelengths, increasing/ }).fill("[400,450,500]");
  await chemistry.getByRole("textbox", { name: /^Transmission at each wavelength/ }).fill("[100,10,1]");
  await chemistry.getByRole("button", { name: "Run calculation" }).click();
  const latest = chemistry.getByRole("region", { name: "Latest result" });
  await latest.getByText("Actions & exports", { exact: true }).click();
  await latest.getByRole("button", { name: "Chart this", exact: true }).click();
  const chart = page.locator(".react-flow__node-chart");
  await expect(chart).toBeAttached();
  await page.getByRole("button", { name: "Fit All" }).click();
  const svg = chart.locator(".chart-canvas-svg");
  const marker = svg.locator('.chart-scientific-point[data-index="1"] circle');
  await expect(marker).toBeAttached();
  const point = () => marker.evaluate(node => {
    const circle = node as SVGCircleElement;
    const screen = new DOMPoint(circle.cx.baseVal.value, circle.cy.baseVal.value)
      .matrixTransform(circle.getScreenCTM()!);
    const local = screen.matrixTransform(circle.ownerSVGElement!.getScreenCTM()!.inverse());
    return { clientX: screen.x, clientY: screen.y, x: local.x, y: local.y };
  });
  const status = chart.locator(".chart-analysis-status[role=status]");
  for (const scale of ["below", "at", "above"] as const) {
    await setChartCanvasScale(page, svg, scale);
    const position = await point();
    await marker.dispatchEvent("pointermove", {
      pointerId: 1, clientX: position.clientX, clientY: position.clientY,
    });
    await expect(status).toContainText("X:");
    const match = (await status.textContent())!.match(/X:\s*([\d.]+).*Y:\s*([\d.]+)/);
    expect(match).not.toBeNull();
    // Synthetic pointer coordinates may be rounded to a physical CSS pixel;
    // for this 100 nm / 2 absorbance-unit fixture tolerate 2 nm and 0.04.
    expect(Math.abs(Number(match![1]) - 450)).toBeLessThan(2);
    expect(Math.abs(Number(match![2]) - 1)).toBeLessThan(0.04);
    const crosshairX = svg.locator(".chart-analysis-crosshair").first();
    expect(Math.abs(Number(await crosshairX.getAttribute("x1")) - position.x)).toBeLessThan(2);
  }

  await page.getByRole("button", { name: "Fit All" }).click();
  await chart.getByRole("button", { name: "Chart tools", exact: true }).click();
  await chart.getByRole("button", { name: "Text label", exact: true }).click();
  await chart.getByLabel("Annotation label", { exact: true }).fill("Known observation");
  await setChartCanvasScale(page, svg, "above");
  const position = await point();
  await svg.dispatchEvent("pointerdown", {
    button: 0, pointerId: 1, clientX: position.clientX, clientY: position.clientY,
  });
  const annotation = svg.locator(".chart-analysis-label");
  await expect(annotation).toHaveText("Known observation");
  expect(Math.abs(Number(await annotation.getAttribute("x")) - position.x)).toBeLessThan(2);
  expect(Math.abs(Number(await annotation.getAttribute("y")) - position.y)).toBeLessThan(2);
});
