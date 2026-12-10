import { readFile } from "node:fs/promises";
import { expect, test, type Page } from "@playwright/test";
import { confirmLibraryNavigation, gotoApp } from "./helpers";
import { reopenSavedGraph } from "./table-workflow-helpers";

async function openInvestigation(page: Page) {
  await page.getByRole("button", { name: "Investigate", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Investigation", exact: true });
  await expect(dialog).toBeVisible();
  return dialog;
}

async function chooseTheme(page: Page, theme: "Dark" | "Light" | "Match system") {
  await page.locator('[data-overlay-trigger="settings"]').click();
  const settings = page.getByRole("dialog", { name: "Settings", exact: true });
  await settings.getByRole("navigation", { name: "Settings sections" })
    .getByRole("button", { name: "General", exact: true }).click();
  await settings.getByRole("radio", { name: theme, exact: true }).click();
  await page.keyboard.press("Escape");
  await expect(settings).toBeHidden();
}

test("saves and resumes a question before the first canvas node exists", async ({ page }, testInfo) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await gotoApp(page);
  const question = "What explains the overnight delay?";
  const dialog = await openInvestigation(page);
  await dialog.getByRole("textbox", { name: "Investigation question" }).fill(question);
  await dialog.getByRole("textbox", { name: "What would a useful answer establish?" }).fill("Compare queue times");
  await dialog.getByRole("button", { name: "Starting structure" }).click();
  await page.getByRole("option", { name: /Start empty/ }).click();
  await dialog.getByRole("button", { name: "Create investigation" }).click();
  await expect(dialog.getByRole("heading", { name: question })).toBeVisible();
  await page.keyboard.press("Escape");
  const resume = page.getByRole("button", { name: "Continue investigation", exact: true });
  await expect(resume).toBeVisible();
  await expect(page.locator(".react-flow__node")).toHaveCount(0);
  const openLibrary = page.locator('[data-overlay-trigger="library"]');
  const library = page.getByRole("dialog", { name: "Chat library" });
  await openLibrary.click();
  await library.getByRole("button", { name: "New chat", exact: true }).first().click();
  await expect(page.getByRole("button", { name: "Continue", exact: true })).toBeVisible();
  await confirmLibraryNavigation(page, library);
  await expect(page.getByRole("button", { name: "Start an investigation" })).toBeVisible();
  await openLibrary.click();
  await library.locator(".library-row").filter({ hasText: "What explains the overnight delay" })
    .getByRole("button", { name: /^Open chat/ }).first().click();
  await expect(library).toBeHidden();
  await expect(page.getByRole("region", { name: "Empty canvas" })).toContainText(question);
  await expect(resume).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("resume-question.png") });
  await resume.click();
  await expect(dialog.getByRole("heading", { name: question })).toBeVisible();
  await expect(dialog).toContainText("Compare queue times");
});

test("keeps a reviewed answer, flags changed evidence, reruns calculations and restores review history", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await gotoApp(page);
  await chooseTheme(page, "Dark");
  const dialog = await openInvestigation(page);
  await dialog.getByRole("button", { name: "Try a worked example", exact: true }).click();
  await expect(dialog.getByRole("heading", { name: "Which option fits our monthly budget?", exact: true })).toBeVisible();
  const detail = dialog.getByRole("region", { name: "Investigation item detail", exact: true });
  const conclusion = dialog.getByRole("button", { name: "Conclusion: Provisional recommendation", exact: true });
  const budget = dialog.getByRole("button", { name: "Assumption: Monthly budget", exact: true });

  await conclusion.click();
  await expect(detail.locator('[data-review-status="unreviewed"]')).toBeVisible();
  await expect(detail).toContainText("Migrate totals $130/month");
  await detail.getByRole("textbox", { name: "Review note", exact: true })
    .fill("Compared recurring totals; migration effort and reliability remain unmeasured.");
  await detail.getByRole("button", { name: "Record review", exact: true }).click();
  await expect(detail.locator('[data-review-status="current"]')).toBeVisible();

  // A separately reviewed item provides a control: a cost edit must not
  // invalidate an unrelated budget simply because both belong to the graph.
  await budget.click();
  await detail.getByRole("textbox", { name: "Review note", exact: true })
    .fill("The tutorial's budget assumption is $200 per month.");
  await detail.getByRole("button", { name: "Record review", exact: true }).click();
  await expect(detail.locator('[data-review-status="current"]')).toBeVisible();

  await dialog.getByRole("button", { name: "Assumption: Illustrative monthly costs", exact: true }).click();
  await detail.getByRole("button", { name: "Show on canvas", exact: true }).click();
  await expect(dialog).toBeHidden();
  const costs = page.locator(".react-flow__node-note").filter({
    has: page.getByRole("columnheader", { name: "Component", exact: true }),
  });
  await costs.getByRole("button", { name: "Edit table", exact: true }).click();
  await costs.getByRole("textbox", { name: "MonthlyUSD, row 3", exact: true }).fill("190");
  await costs.getByRole("button", { name: "Save table", exact: true }).click();
  await expect(costs.getByRole("table", { name: "Table data", exact: true }).getByRole("row").nth(3))
    .toContainText("190");
  await page.getByRole("button", { name: "Fit All", exact: true }).click();

  await openInvestigation(page);
  await conclusion.click();
  await expect(detail.locator('[data-review-status="needs_review"]')).toBeVisible();
  await expect(detail).toContainText("Migrate totals $130/month");
  const changes = detail.getByRole("region", { name: "Changed inputs", exact: true });
  await changes.getByRole("button", { name: "Illustrative monthly costs", exact: true }).click();
  await expect(changes).toContainText("Migrate,Hosting,90");
  await expect(changes).toContainText("Migrate,Hosting,190");
  await expect(changes.locator("mark:visible")).toHaveText(["Migrate,Hosting,90", "Migrate,Hosting,190"]);
  const darkImage = testInfo.outputPath("investigation-changed-inputs-dark.png");
  await page.screenshot({ path: darkImage });
  await testInfo.attach("Changed evidence in dark theme", { path: darkImage, contentType: "image/png" });
  await budget.click();
  await expect(detail.locator('[data-review-status="current"]')).toBeVisible();

  await page.keyboard.press("Escape");
  await chooseTheme(page, "Light");
  await openInvestigation(page);
  await conclusion.click();
  await changes.getByRole("button", { name: "Illustrative monthly costs", exact: true }).click();
  const lightImage = testInfo.outputPath("investigation-changed-inputs-light.png");
  await page.screenshot({ path: lightImage });
  await testInfo.attach("Changed evidence in light theme", { path: lightImage, contentType: "image/png" });

  // Fit the report itself before reading its rendered table. At Fit All's
  // semantic zoom the canvas intentionally renders compact node summaries.
  await dialog.getByRole("button", { name: "Evidence: Calculated cost comparison", exact: true }).click();
  await detail.getByRole("button", { name: "Show on canvas", exact: true }).click();
  await expect(dialog).toBeHidden();
  const report = page.locator(".react-flow__node-artifact");
  const migrateRow = report.locator(".artifact-node-document-content")
    .getByRole("row").filter({ hasText: "Migrate" });
  await expect(migrateRow.getByRole("cell", { name: "130", exact: true })).toBeAttached();
  const beforeImage = testInfo.outputPath("investigation-calculation-before.png");
  await page.screenshot({ path: beforeImage });
  await testInfo.attach("Preserved calculation before rerun", { path: beforeImage, contentType: "image/png" });
  await openInvestigation(page);
  await conclusion.click();
  await detail.getByRole("textbox", { name: "Review note", exact: true }).fill("Check the revised totals.");
  await dialog.getByRole("button", { name: "Preview affected steps", exact: true }).click();
  const runner = page.getByRole("dialog", { name: "Graph runner", exact: true });
  await expect(runner).toBeVisible();
  await runner.getByRole("button", { name: "Preview run", exact: true }).click();
  const preview = runner.getByRole("region", { name: "Run preview", exact: true });
  await expect(preview.getByRole("listitem")).toHaveCount(2);
  await expect(migrateRow.getByRole("cell", { name: "130", exact: true })).toBeAttached();
  await expect(runner).toContainText("No downstream steps.");
  await runner.getByRole("button", { name: "Run to here", exact: true }).click();
  await expect(runner.getByRole("region", { name: "Latest run", exact: true }).getByRole("status"))
    .toHaveText("Completed");
  await expect(migrateRow.getByRole("cell", { name: "230", exact: true })).toBeAttached();
  await page.keyboard.press("Escape");
  await expect(runner).toBeHidden();
  const afterImage = testInfo.outputPath("investigation-calculation-after.png");
  await page.screenshot({ path: afterImage });
  await testInfo.attach("Recomputed calculation with previous conclusion retained", { path: afterImage, contentType: "image/png" });

  await openInvestigation(page);
  await conclusion.click();
  await expect(detail.locator('[data-review-status="needs_review"]')).toBeVisible();
  await expect(detail.getByRole("textbox", { name: "Review note", exact: true })).toHaveValue("Check the revised totals.");
  await expect(detail.getByRole("button", { name: "Record review", exact: true })).toBeDisabled();
  await expect(detail).toContainText("Migrate totals $130/month");
  await detail.getByRole("button", { name: "Edit text", exact: true }).click();
  await detail.getByRole("textbox", { name: "Item content", exact: true })
    .fill("Keep current costs $160/month and fits the $200 budget. Migrate now costs $230/month and exceeds it. These remain invented tutorial inputs.");
  await detail.getByRole("button", { name: "Save text", exact: true }).click();
  await detail.getByRole("textbox", { name: "Review note", exact: true })
    .fill("Rechecked the recomputed report after the hosting assumption changed.");
  await detail.getByRole("button", { name: "I checked the updated inputs" }).click();
  await detail.getByRole("button", { name: "Record review", exact: true }).click();
  await expect(detail.locator('[data-review-status="current"]')).toBeVisible();
  await detail.getByRole("button", { name: "Review history (2)", exact: true }).click();
  await expect(detail).toContainText("Migrate totals $130/month");
  await expect(detail).toContainText("Migrate now costs $230/month");

  const downloadPromise = page.waitForEvent("download");
  await dialog.getByRole("button", { name: "Export report", exact: true }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.md$/);
  const reportPath = await download.path();
  expect(reportPath).toBeTruthy();
  const markdown = await readFile(reportPath!, "utf8");
  expect(markdown).toContain("Which option fits our monthly budget?");
  expect(markdown).toContain("Migrate now costs $230/month");
  expect(markdown).toContain("Compared recurring totals");

  await page.keyboard.press("Escape");
  await reopenSavedGraph(page);
  await openInvestigation(page);
  await conclusion.click();
  await expect(detail.locator('[data-review-status="current"]')).toBeVisible();
  await expect(detail).toContainText("Migrate now costs $230/month");
  await expect(detail.getByRole("button", { name: "Review history (2)", exact: true })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Assumption: Illustrative monthly costs", exact: true })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Experiment: Monthly totals by option", exact: true })).toBeVisible();
  await expect(detail.getByRole("region", { name: "Evidence relationships", exact: true }))
    .toContainText("Calculated cost comparison supports Provisional recommendation");
  await budget.click();
  await expect(detail.locator('[data-review-status="current"]')).toBeVisible();

  // Exercise the real dialog focus boundary and keyboard entry point.
  await page.keyboard.press("Escape");
  const opener = page.getByRole("button", { name: "Investigate", exact: true });
  await expect(opener).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(opener).toBeFocused();
  await chooseTheme(page, "Match system");
});

test("audits a reversal of evidence without any text change, including after reopen", async ({ page }, testInfo) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.setViewportSize({ width: 1280, height: 900 });
  await gotoApp(page);
  const dialog = await openInvestigation(page);
  const button = (name: string) => dialog.getByRole("button", { name, exact: true });
  const field = (name: string) => dialog.getByRole("textbox", { name, exact: true });
  const choose = async (name: string, label: string) => {
    await button(name).click();
    await page.getByRole("option", { name: new RegExp(label) }).click();
  };
  await field("Investigation question").fill("Can we retire the legacy queue?");
  await field("What would a useful answer establish?").fill("All clients have moved to the replacement.");
  await choose("Starting structure", "Start empty");
  await button("Create investigation").click();
  for (const [role, title, text] of [
    ["Evidence", "Queue log", "Three retries on the legacy queue during the pilot."],
    ["Conclusion", "Retirement decision", "Ready to retire the queue."],
  ]) {
    await button("Add an item").click();
    await choose("Item role", role);
    await field("Item title").fill(title);
    await field("Item content").fill(text);
    await button("Add item").click();
    await expect(button(role + ": " + title)).toHaveAttribute("aria-pressed", "true");
  }
  const detail = dialog.getByRole("region", { name: "Investigation item detail" });
  const status = detail.locator("[data-review-status]");
  await expect(detail).toContainText("No linked inputs");
  await button("Add a relationship").click();
  await button("Add relationship").click();
  await button("Inspect inputs (1)").click();
  await expect(detail.getByRole("region", { name: "Inspect inputs (1)" })).toContainText("Three retries");
  await field("Review note").fill("Pilot assumed to be the only traffic.");
  await button("Record review").click();
  await expect(status).toHaveAttribute("data-review-status", "current");
  await button("Remove relationship from Queue log to Retirement decision").click();
  await expect(status).toHaveAttribute("data-review-status", "needs_review");
  if (await button("Add a relationship").getAttribute("aria-expanded") === "false") await button("Add a relationship").click();
  await choose("Relationship", "Contradicts");
  await button("Add relationship").click();
  const diff = detail.getByRole("list", { name: "Relationship changes" });
  await expect(diff).toContainText("Removed Queue log supports Retirement decision");
  await expect(diff).toContainText("Added Queue log contradicts Retirement decision");
  await expect(detail).toContainText("Ready to retire the queue.");
  await page.keyboard.press("Escape");
  await reopenSavedGraph(page);
  await openInvestigation(page);
  await button("Conclusion: Retirement decision").click();
  await expect(status).toHaveAttribute("data-review-status", "needs_review");
  await expect(diff).toContainText("Removed Queue log supports Retirement decision");
  await expect(diff).toContainText("Added Queue log contradicts Retirement decision");
  await diff.scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("relationship-reversal.png") });
  const pending = page.waitForEvent("download");
  await button("Export report").click();
  const report = await readFile(await (await pending).path(), "utf8");
  expect(report).toMatch(/Relationships at review[\s\S]+n\d+ supports n\d+/);
  expect(report).toMatch(/Explicit relationships[\s\S]+n\d+ contradicts n\d+/);
  await page.keyboard.press("Escape");
});

test("an edit in another tab requires a fresh inspection and keeps the draft local", async ({ page, context }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await gotoApp(page);
  const dialog = await openInvestigation(page);
  await dialog.getByRole("button", { name: "Try a worked example" }).click();
  await dialog.getByRole("button", { name: "Conclusion: Provisional recommendation" }).click();
  const note = dialog.getByRole("textbox", { name: "Review note" });
  await note.fill("Check for revised budget.");

  // gotoApp resets the shared canvas. Join the existing graph in this tab.
  const second = await context.newPage();
  await second.goto("/");
  await expect(second.locator('.app-shell[data-connection-status="open"]')).toBeAttached();
  const welcome = second.getByRole("dialog", { name: "Welcome to Graphlink" });
  if (await welcome.isVisible()) await second.keyboard.press("Escape");
  const editor = await openInvestigation(second);
  await editor.getByRole("button", { name: "Conclusion: Provisional recommendation" }).click();
  await expect(editor.getByRole("textbox", { name: "Review note" })).toHaveValue("");
  await editor.getByRole("button", { name: "Assumption: Monthly budget" }).click();
  await editor.getByRole("button", { name: "Edit text", exact: true }).click();
  await editor.getByRole("textbox", { name: "Item content" }).fill("Our new monthly limit is $110.");
  await editor.getByRole("button", { name: "Save text", exact: true }).click();

  await expect(dialog).toContainText("Inputs changed while you were writing");
  const review = dialog.getByRole("button", { name: "Record review", exact: true });
  await expect(review).toBeDisabled();
  await expect(note).toHaveValue("Check for revised budget.");
  await page.setViewportSize({ width: 375, height: 760 });
  await dialog.getByRole("button", { name: /Inspect inputs/ }).click();
  await expect(dialog.getByRole("region", { name: /Inspect inputs/ })).toContainText("Our new monthly limit is $110.");
  const overflow = await dialog.locator(".overlay-dialog-body").evaluate(el => el.scrollWidth - el.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await dialog.getByRole("button", { name: "I checked the updated inputs" }).click();
  await note.fill("At $110 neither option fits.");
  await review.click();
  await expect(note).toHaveValue("");
  await editor.getByRole("button", { name: "Conclusion: Provisional recommendation" }).click();
  await expect(editor).toContainText("At $110 neither option fits.");
  await second.close();
});
