import { expect, test } from "@playwright/test";

test("visitor opens an isolated sample conversation and its customer chat", async ({
  page,
}) => {
  await page.goto("/demo");

  await expect(page.getByText(/private temporary session/i)).toBeVisible();
  const sample = page.locator('[data-conversation-id]').filter({
    hasText: "DEMO-AWB-UNREACHABLE-EN",
  });
  await expect(sample).toBeVisible();
  await sample.click();

  await expect(
    page.getByText("Reason: CUSTOMER_NOT_REACHABLE · Language: en"),
  ).toBeVisible();
  const chatPagePromise = page.waitForEvent("popup");
  await page.getByRole("link", { name: "Open customer chat" }).click();
  const chatPage = await chatPagePromise;
  await expect(chatPage.getByRole("heading", { name: "Customer chat preview" })).toBeVisible();
  await expect(chatPage.getByRole("log")).toContainText("couldn't deliver");
});
