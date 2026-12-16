import { expect, test } from "@playwright/test";

test("satellite registration, key, heartbeat, room change and revocation", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/satellites");
  await expect(page.getByRole("link", { name: "Сателлиты" })).toHaveAttribute("aria-current", "page");
  await page.getByRole("button", { name: "Добавить сателлит" }).click();
  await page.getByLabel("Имя", { exact: true }).fill("Тестовый ESP32");
  await page.getByLabel("Комната", { exact: true }).selectOption("Кухня");
  await page.getByRole("button", { name: "Сохранить" }).click();

  const keyDialog = page.getByRole("dialog", { name: "Ключ сателлита" });
  await expect(keyDialog).toBeVisible();
  const key = await keyDialog.getByLabel("Статический ключ").inputValue();
  expect(key).toMatch(/^[a-zA-Z0-9_-]{43}$/);
  await keyDialog.getByRole("button", { name: "Копировать" }).click();
  await expect(keyDialog.getByRole("status")).toHaveText("Ключ скопирован.");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(key);
  await keyDialog.getByRole("button", { name: "Готово" }).click();

  const card = page.getByRole("article").filter({ hasText: "Тестовый ESP32" });
  await expect(card).toContainText("Ожидает подключения");
  await expect(card.getByLabel("SATELLITE_KEY", { exact: true })).toHaveValue(key);
  await expect(card.locator(".satellite-key label")).toHaveCount(0);
  await expect(card.locator(".satellite-identity svg")).toHaveCount(1);
  await expect(card.locator(".device-room")).toHaveText("Кухня");
  await expect(card.locator(".device-room svg")).toHaveCount(0);
  await expect(card.getByText("Последний heartbeat", { exact: false })).toHaveCount(0);
  const heartbeat = () => page.request.post("/api/satellite/v1/heartbeat", {
    headers: { Authorization: `Bearer ${key}` },
  });
  expect(await (await heartbeat()).json()).toEqual({ heartbeat_interval_s: 15 });
  await expect(card).toContainText("В сети");
  await expect(card.locator("time")).toBeHidden();
  await card.getByText("В сети", { exact: true }).hover();
  const tooltip = card.getByRole("tooltip");
  await expect(tooltip).toBeVisible();
  await expect(tooltip).toHaveText(/^\d{2}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2}$/);
  await expect(tooltip).toHaveAttribute("datetime", /\d{4}-\d{2}-\d{2}T/);

  await card.getByRole("button", { name: "Изменить" }).click();
  await page.getByLabel("Имя", { exact: true }).fill("Сателлит в спальне");
  await page.getByLabel("Комната", { exact: true }).selectOption("Спальня");
  await page.getByRole("button", { name: "Сохранить" }).click();
  const renamed = page.getByRole("article").filter({ hasText: "Сателлит в спальне" });
  await expect(renamed).toContainText("Спальня");
  await page.reload();
  await expect(renamed).toContainText("В сети");
  await expect(renamed.getByLabel("SATELLITE_KEY", { exact: true })).toHaveValue(key);
  await page.evaluate(() => navigator.clipboard.writeText(""));
  await renamed.getByRole("button", { name: "Копировать" }).click();
  await expect(renamed.getByRole("status")).toHaveText("Ключ скопирован.");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(key);

  const devices = await (await page.request.get("/api/devices")).json();
  const bedroom = devices.find((device: { id: string }) => device.id === "103");
  try {
    expect((await page.request.patch("/api/devices/103", {
      data: { name: bedroom.name, room: "Временная комната" },
    })).ok()).toBeTruthy();
    await expect(renamed).toContainText("Комната недоступна");
  } finally {
    await page.request.patch("/api/devices/103", { data: { name: bedroom.name, room: bedroom.room } });
  }

  await renamed.getByRole("button", { name: "Удалить" }).click();
  let removal = page.getByRole("dialog", { name: "Удалить сателлит" });
  await removal.getByRole("button", { name: "Отмена" }).click();
  await expect(renamed).toBeVisible();
  await renamed.getByRole("button", { name: "Удалить" }).click();
  removal = page.getByRole("dialog", { name: "Удалить сателлит" });
  await removal.getByRole("button", { name: "Удалить", exact: true }).click();
  await expect(renamed).toHaveCount(0);
  expect((await heartbeat()).status()).toBe(401);
});
