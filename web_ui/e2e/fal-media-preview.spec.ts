import { expect, test, type Locator } from "@playwright/test";
import { gotoApp } from "./helpers";

async function expectPixel(image: Locator, rgba: number[]) {
  await image.scrollIntoViewIfNeeded();
  await expect.poll(() => image.evaluate((element: HTMLImageElement) => {
    if (!element.complete || !element.naturalWidth) return null;
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 1;
    const context = canvas.getContext("2d");
    if (!context) return null;
    context.drawImage(element, 0, 0, 1, 1);
    return Array.from(context.getImageData(0, 0, 1, 1).data);
  })).toEqual(rgba);
}

test("cached Fal previews stay with their jobs as the gallery advances", async ({ page, request }) => {
  // Keep the long Studio card (including its lazy-loaded gallery) inside the
  // canvas viewport instead of relying on an offscreen React Flow node.
  await page.setViewportSize({ width: 1600, height: 2200 });
  await gotoApp(page);
  const complete = async (color: string) => {
    const response = await request.post("/api/e2e/fal-media/complete/" + color);
    expect(response.ok()).toBeTruthy();
  };
  const gallery = page.getByRole("region", { name: "Generated media library" });
  const image = (color: string) => gallery.getByRole("img", { name: color, exact: true });
  // Do not use page.route: Playwright routing disables Chromium's HTTP cache.
  await complete("red");
  await expect(image("red")).toBeAttached();
  await page.getByRole("button", { name: "Fit All" }).click();
  await expectPixel(image("red"), [255, 0, 0, 255]);
  const redSrc = (await image("red").getAttribute("src")) ?? "";
  expect(redSrc).toContain("/job/");

  await complete("blue");
  await expect(image("blue")).toBeAttached();
  const blueSrc = (await image("blue").getAttribute("src")) ?? "";
  expect(blueSrc).toContain("/job/");
  expect(blueSrc).not.toBe(redSrc);
  await expectPixel(image("blue"), [0, 0, 255, 255]);
  await expect(image("red")).toHaveAttribute("src", redSrc);
  await expectPixel(image("red"), [255, 0, 0, 255]);

  await complete("green");
  await expectPixel(image("green"), [0, 255, 0, 255]);
  await gallery.getByRole("button", { name: /Previous outputs/ }).click();
  await expect(image("red")).toHaveAttribute("src", redSrc);
  await expect(image("blue")).toHaveAttribute("src", blueSrc);
  await expectPixel(image("red"), [255, 0, 0, 255]);
  await expectPixel(image("blue"), [0, 0, 255, 255]);
});
