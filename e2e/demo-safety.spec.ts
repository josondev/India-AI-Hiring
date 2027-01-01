import { expect, test } from "@playwright/test";

test("demo displays customer input as text and rejects unknown sample IDs", async ({
  page,
  request,
}) => {
  const unknown = await request.get("/api/demo/conversations/not-a-demo-id");
  expect(unknown.status()).toBe(404);

  const listing = await request.get("/api/demo/conversations");
  const { conversations } = await listing.json();
  const sample = conversations.find(
    (item: { reason_code: string }) =>
      item.reason_code === "CUSTOMER_NOT_REACHABLE",
  );
  await page.goto(`/demo/chat/${sample.id}`);

  const payload = "<script>window.demoPwned = true</script>";
  await page.getByRole("textbox", { name: "Your message" }).fill(payload);
  await page.getByRole("button", { name: "Send" }).click();

  await expect(page.getByRole("log")).toContainText(payload);
  await expect(page.locator("#messages script")).toHaveCount(0);
});
