import { expect, type Page } from "@playwright/test";
export async function expectReviewGutters(page: Page) {
  const gutters = await page.locator(".desk").evaluate((desk) =>
    [".inbox-head", ".reading", ".inspector"].map((selector) => {
      const style = getComputedStyle(desk.querySelector(selector)!);
      return [style.paddingLeft, style.paddingRight];
    }),
  );
  const gutter =
    page.viewportSize()!.width <= 780
      ? "16px"
      : page.viewportSize()!.width <= 1200
        ? "20px"
        : "24px";
  expect(gutters).toEqual(Array(3).fill([gutter, gutter]));
}
