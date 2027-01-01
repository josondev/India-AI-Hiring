import { expect, test } from "@playwright/test";

test("visitor confirms a refusal resolution and sees simulated completion", async ({
  page,
  request,
}) => {
  const listing = await request.get("/api/demo/conversations");
  expect(listing.ok()).toBeTruthy();
  const { conversations } = await listing.json();
  const refusal = conversations.find(
    (item: { reason_code: string }) => item.reason_code === "CUSTOMER_REFUSED",
  );
  expect(refusal).toBeTruthy();

  await page.goto(`/demo/chat/${refusal.id}`);
  const log = page.getByRole("log");
  await expect(log).toContainText("refused");
  await page.getByRole("textbox", { name: "Your message" }).fill("YES");
  await page.getByRole("button", { name: "Send" }).click();

  await expect(log).toContainText("confirmed");
  await expect(page.getByRole("status")).toContainText(
    "no real delivery-system write was made",
  );
});
