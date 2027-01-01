import { expect, test } from "@playwright/test";

test("demo displays customer input as text and rejects unknown sample IDs", async ({
  page,
}) => {
  await page.goto("/demo");
  const unknownStatus = await page.evaluate(async () => {
    const response = await fetch("/api/demo/conversations/not-a-demo-id");
    return response.status;
  });
  expect(unknownStatus).toBe(404);
  await page.locator(".conversation").filter({
    hasText: "CUSTOMER_NOT_REACHABLE",
  }).click();
  const chatPromise = page.waitForEvent("popup");
  await page.getByRole("link", { name: "Open customer chat" }).click();
  const chat = await chatPromise;

  const payload = "<script>window.demoPwned = true</script>";
  await chat.getByRole("textbox", { name: "Your message" }).fill(payload);
  await chat.getByRole("button", { name: "Send" }).click();

  await expect(chat.getByRole("log")).toContainText(payload);
  await expect(chat.locator("#messages script")).toHaveCount(0);
});
