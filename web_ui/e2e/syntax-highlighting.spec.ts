import { expect, test, type Locator, type Page } from "@playwright/test";
import { gotoApp } from "./helpers";

type Theme = "Dark" | "Light" | "Match system";

async function setTheme(page: Page, theme: Theme) {
  await page.locator('[data-overlay-trigger="settings"]').click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  await settings.getByRole("button", { name: "General", exact: true }).click();
  await settings.getByRole("radiogroup", { name: "Theme", exact: true })
    .getByRole("radio", { name: theme, exact: true }).click();
  if (theme === "Match system") {
    await expect(page.locator("html")).not.toHaveAttribute("data-theme", /.+/);
  } else {
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme.toLowerCase());
  }
  await page.keyboard.press("Escape");
  await expect(settings).toBeHidden();
}

async function assertTokenColor(page: Page, token: Locator, role: string): Promise<string> {
  const hex = await page.locator("html").evaluate((root, name) =>
    getComputedStyle(root).getPropertyValue("--gl-syntax-" + name).trim(), role);
  expect(hex).toMatch(/^#[0-9a-f]{6}$/i);
  const rgb = [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16));
  const color = "rgb(" + rgb.join(", ") + ")";
  await expect(token).toHaveCSS("color", color);
  return color;
}

const fence = String.fromCharCode(96).repeat(3);
const source = [
  "// Typed greeting",
  "function greet(name: string): string {",
  "  const count = 42;",
  '  return "Hello " + name + count;',
  "}",
  "",
].join("\n");
const diff = "-const count = 41;\n+const count = 42;\n";
const markdown = fence + "typescript\n" + source + fence + "\n\n" + fence + "diff\n" + diff + fence;

test("renders chromatic syntax and diffs in both live themes without changing source", async ({ page }, testInfo) => {
  await gotoApp(page);
  const initial = await page.locator("html").getAttribute("data-theme");
  const restore: Theme = initial === "light" ? "Light" : initial === "dark" ? "Dark" : "Match system";

  await page.getByRole("button", { name: "Add a note" }).click();
  const note = page.locator(".react-flow__node-note").first();
  await note.locator(".note-node-markdown").dblclick();
  const editor = note.locator(".note-node-editor");
  await editor.fill(markdown);
  await editor.press("Tab");

  const code = note.locator("pre > code.language-typescript");
  const patch = note.locator("pre > code.language-diff");
  await expect(code).toHaveClass(/hljs/);
  await expect(patch).toHaveClass(/hljs/);
  await expect.poll(() => code.textContent()).toBe(source);
  await expect.poll(() => patch.textContent()).toBe(diff);

  const palette = new Map<Theme, string[]>();
  try {
    for (const theme of ["Dark", "Light"] as const) {
      await setTheme(page, theme);
      const colors = await Promise.all([
        assertTokenColor(page, code.locator(".hljs-keyword").first(), "keyword"),
        assertTokenColor(page, code.locator(".hljs-string").first(), "string"),
        assertTokenColor(page, code.locator(".hljs-number").first(), "number"),
        assertTokenColor(page, code.locator(".hljs-comment").first(), "comment"),
        assertTokenColor(page, code.locator(".hljs-title.function_").first(), "function"),
        assertTokenColor(page, patch.locator(".hljs-addition").first(), "addition"),
        assertTokenColor(page, patch.locator(".hljs-deletion").first(), "deletion"),
      ]);
      expect(new Set(colors).size).toBe(colors.length);
      palette.set(theme, colors);

      // Capture the real production renderer, not a synthetic HTML mock.
      const codeBlock = note.locator(".node-md-code-block").first();
      const diffBlock = note.locator(".node-md-code-block").last();
      for (const [name, block] of [["code", codeBlock], ["diff", diffBlock]] as const) {
        await block.scrollIntoViewIfNeeded();
        const path = testInfo.outputPath("syntax-" + theme.toLowerCase() + "-" + name + ".png");
        await block.screenshot({ path, animations: "disabled" });
        await testInfo.attach(theme + " " + name, { path, contentType: "image/png" });
      }
      expect(await code.textContent()).toBe(source);
      expect(await patch.textContent()).toBe(diff);
    }
    expect(palette.get("Dark")).not.toEqual(palette.get("Light"));
  } finally {
    await setTheme(page, restore);
  }
});
