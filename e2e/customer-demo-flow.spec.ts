import { expect, test } from "@playwright/test";

test("visitor confirms a refusal resolution and sees simulated completion", async ({
  page,
}) => {
  await page.goto("/demo");
  await page.locator(".conversation").filter({ hasText: "CUSTOMER_REFUSED" }).click();
  const chatPromise = page.waitForEvent("popup");
  await page.getByRole("link", { name: "Open customer chat" }).click();
  const chat = await chatPromise;
  const log = chat.getByRole("log");
  await expect(log).toContainText("refused");
  await chat.getByRole("textbox", { name: "Your message" }).fill("YES");
  await chat.getByRole("button", { name: "Send" }).click();

  await expect(log.locator(".agent").last()).toHaveText("Live test response");
  await expect(log).toContainText("Live test response");
  await expect(log).toContainText("simulated update");
  const messages = await log.locator(".message").allTextContents();
  expect(messages.findIndex((message) => message === "YES")).toBeLessThan(
    messages.findIndex((message) => message.includes("Live test response")),
  );
  await expect(chat.getByRole("status")).toContainText(
    "no real delivery-system write was made",
  );
});
