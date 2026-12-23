import { expect, test } from "@playwright/test";

test.use({ trace: "off", screenshot: "off", video: "off" });

test("satellite registration, key, heartbeat, room change and revocation", async ({ page, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/devices");
  const satelliteLink = page.getByRole("link", { name: "Сателлиты", exact: true });
  const count = satelliteLink.locator(".nav-count");
  await expect(count).toHaveText("0");
  await satelliteLink.click();
  await expect(satelliteLink).toHaveAttribute("aria-current", "page");
  await page.getByRole("button", { name: "Добавить сателлит" }).click();
  await page.getByLabel("Имя", { exact: true }).fill("Тестовый ESP32");
  await page.getByLabel("Комната", { exact: true }).selectOption("Кухня");
  await page.getByRole("button", { name: "Сохранить" }).click();

  const keyDialog = page.getByRole("dialog", { name: "Ключ сателлита" });
  await expect(keyDialog).toBeVisible();
  const key = (await keyDialog.getByRole("group", { name: "Статический ключ" }).locator("code").textContent()) ?? "";
  expect(/^[a-zA-Z0-9_-]{43}$/.test(key)).toBe(true);
  await keyDialog.getByRole("button", { name: "Копировать" }).click();
  await expect(keyDialog.getByRole("status")).toHaveText("Ключ скопирован.");
  expect((await page.evaluate(() => navigator.clipboard.readText())) === key).toBe(true);
  await keyDialog.getByRole("button", { name: "Готово" }).click();
  await expect(count).toHaveText("1");
  await page.getByRole("link", { name: "Устройства", exact: true }).click();
  await expect(count).toHaveText("1");
  await satelliteLink.click();

  const card = page.getByRole("article").filter({ hasText: "Тестовый ESP32" });
  await expect(card.getByRole("img", { name: "Ожидает подключения" })).toBeVisible();
  const keyText = card.getByRole("group", { name: "SATELLITE_KEY" }).locator("code");
  expect((await keyText.textContent()) === key).toBe(true);
  await expect(keyText).toHaveCSS("white-space", "nowrap");
  await expect.poll(() => keyText.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);
  await expect(card.locator("textarea, .satellite-key-label")).toHaveCount(0);
  await expect(card.locator(".satellite-identity svg")).toHaveCount(1);
  await expect(card.locator(".device-room")).toHaveText("Кухня");
  await expect(card.locator(".device-room svg")).toHaveCount(0);
  await expect(card.getByText("Последний heartbeat", { exact: false })).toHaveCount(0);
  const heartbeat = () => page.request.post("/api/satellite/v1/heartbeat", {
    headers: { Authorization: `Bearer ${key}` },
  });
  expect(await (await heartbeat()).json()).toEqual({ heartbeat_interval_s: 15 });
  const indicator = card.getByRole("img", { name: "В сети" });
  await expect(indicator).toBeVisible();
  await expect(card.locator("time")).toBeHidden();
  await indicator.hover();
  const tooltip = card.getByRole("tooltip");
  await expect(tooltip).toBeVisible();
  await expect(tooltip).toContainText("В сети");
  await expect(tooltip.locator("time")).toHaveText(/^\d{2}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2}$/);
  await expect(tooltip.locator("time")).toHaveAttribute("datetime", /\d{4}-\d{2}-\d{2}T/);

  await page.setViewportSize({ width: 320, height: 844 });
  await page.mouse.move(0, 0);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => keyText.evaluate(element => element.scrollWidth - element.clientWidth)).toBe(0);
  const actions = card.getByRole("button", { name: /Действия сателлита/ });
  const menu = card.getByRole("menu");
  const edit = menu.getByRole("menuitem", { name: "Изменить" });
  const remove = menu.getByRole("menuitem", { name: "Удалить" });
  await expect(card.getByRole("button", { name: /^(Изменить|Удалить)$/ })).toHaveCount(0);
  await actions.press("Enter");
  await expect(actions).toHaveAttribute("aria-expanded", "true");
  await expect(edit).toBeFocused();
  await page.keyboard.press("ArrowDown");
  await expect(remove).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  await expect(actions).toBeFocused();
  await actions.click();
  await expect(menu).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await page.getByRole("heading", { name: "Сателлиты", exact: true }).click();
  await expect(menu).toBeHidden();
  await actions.click();
  await edit.click();
  await page.getByLabel("Имя", { exact: true }).fill("Сателлит в спальне");
  await page.getByLabel("Комната", { exact: true }).selectOption("Спальня");
  await page.getByRole("button", { name: "Сохранить" }).click();
  const renamed = page.getByRole("article").filter({ hasText: "Сателлит в спальне" });
  await expect(renamed).toContainText("Спальня");
  await page.reload();
  await expect(renamed.getByRole("img", { name: "В сети" })).toBeVisible();
  expect((await renamed.getByRole("group", { name: "SATELLITE_KEY" }).locator("code").textContent()) === key).toBe(true);
  await page.evaluate(() => navigator.clipboard.writeText(""));
  await renamed.getByRole("button", { name: "Копировать" }).click();
  await expect(renamed.getByRole("status")).toHaveText("Ключ скопирован.");
  expect((await page.evaluate(() => navigator.clipboard.readText())) === key).toBe(true);
  await page.evaluate(() => {
    Object.defineProperty(navigator, "clipboard", { value: undefined });
    document.execCommand = () => false;
  });
  await renamed.getByRole("button", { name: "Копировать" }).click();
  await expect(renamed.getByRole("status")).toHaveText("Скопируйте выделенный ключ вручную.");
  expect((await page.evaluate(() => window.getSelection()?.toString())) === key).toBe(true);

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

  const renamedActions = renamed.getByRole("button", { name: /Действия сателлита/ });
  const renamedRemove = renamed.getByRole("menuitem", { name: "Удалить" });
  await renamedActions.click();
  await renamedRemove.click();
  const removal = page.getByRole("dialog", { name: "Удалить сателлит" });
  await removal.getByRole("button", { name: "Отмена" }).click();
  await expect(renamed).toBeVisible();
  await expect(renamedActions).toBeFocused();
  await renamedActions.click();
  await renamedRemove.click();
  await removal.getByRole("button", { name: "Удалить", exact: true }).click();
  await expect(renamed).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Добавить сателлит" })).toBeFocused();
  await page.getByRole("button", { name: "Открыть меню" }).click();
  await expect(count).toHaveText("0");
  expect((await heartbeat()).status()).toBe(401);
});
