import { expect, test } from "@playwright/test";

test("desktop: commissioning, editing, two-browser sync and removal", async ({
  page,
  context,
}, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.goto("/");
  await expect(
    page.getByText("Деморежим · Устройства виртуальные", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Орбитальный свет" }),
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("desktop.png"),
    fullPage: true,
  });
  await page
    .getByRole("button", { name: "Добавить устройство", exact: true })
    .click();
  await page
    .getByRole("textbox", { name: "Matter-код", exact: true })
    .fill("invalid");
  await page.getByRole("button", { name: "Подключить", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText(
    "Проверьте введённые данные",
  );
  await page
    .getByRole("textbox", { name: "Matter-код", exact: true })
    .fill("34970112332");
  await page.getByRole("button", { name: "Подключить", exact: true }).click();
  await expect(
    page.getByText("Соединение установлено", { exact: true }),
  ).toBeVisible();
  await page
    .getByRole("textbox", { name: "Название", exact: true })
    .fill("Тестовая лампа");
  await page
    .getByRole("combobox", { name: "Комната", exact: true })
    .fill("Мастерская");
  await page.getByRole("button", { name: "Готово", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Тестовая лампа" }),
  ).toBeVisible();
  const second = await context.newPage();
  await second.goto("/");
  const toggle = page.getByRole("switch", {
    name: "Тестовая лампа: Основной свет",
  });
  await toggle.click();
  await expect(toggle).toBeChecked();
  await expect(
    second.getByRole("switch", { name: "Тестовая лампа: Основной свет" }),
  ).toBeChecked();
  await page.reload();
  await expect(
    page.getByRole("switch", { name: "Тестовая лампа: Основной свет" }),
  ).toBeChecked();
  await page.getByRole("button", { name: "Настроить Тестовая лампа" }).click();
  await page
    .getByRole("button", { name: "Удалить устройство", exact: true })
    .click();
  await page.getByRole("button", { name: "Да, удалить", exact: true }).click();
  await expect(
    second.getByRole("heading", { name: "Тестовая лампа" }),
  ).toHaveCount(0);
  await second.close();
  expect(errors).toEqual([]);
});

test("background operation survives closing the dialog and page reload", async ({
  page,
}) => {
  await page.goto("/");
  await page
    .getByRole("button", { name: "Добавить устройство", exact: true })
    .click();
  await page
    .getByRole("textbox", { name: "Matter-код", exact: true })
    .fill("34970112332");
  await page.getByRole("button", { name: "Подключить", exact: true }).click();
  await expect(
    page.getByText("Устанавливаем связь", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Закрыть", exact: true }).click();
  await page.reload();
  await expect(
    page.getByRole("heading", { name: "Новый свет", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Настроить Новый свет" }).click();
  await page
    .getByRole("button", { name: "Удалить устройство", exact: true })
    .click();
  await page.getByRole("button", { name: "Да, удалить", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Новый свет", exact: true }),
  ).toHaveCount(0);
});

test("mobile: navigation, filters, offline state and pairing failure", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "Орбитальный свет" }),
  ).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390,
  );
  await page.screenshot({
    path: testInfo.outputPath("mobile.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: "Не в сети", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Климатический сенсор" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Орбитальный свет" }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "Открыть меню" }).click();
  await page.getByRole("button", { name: "Комнаты", exact: true }).click();
  await page.getByRole("button", { name: /Кабинет Устройств/ }).click();
  await expect(
    page.getByRole("heading", { name: "Рабочая станция" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Орбитальный свет" }),
  ).toHaveCount(0);
  await page
    .getByRole("button", { name: "Добавить устройство", exact: true })
    .click();
  await page
    .getByRole("textbox", { name: "Matter-код", exact: true })
    .fill("00000000000");
  await page.getByRole("button", { name: "Подключить", exact: true }).click();
  await expect(
    page.getByText("Подключение не подтверждено", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText(/Устройство не найдено. Откройте/)).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath("mobile-dialog.png") });
});

test("voice page shows the journal on mobile, survives reconnect and reload", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const entries: object[] = [];
  const sample = {
    status: { ready: true, models_ready: true, audio_source: "none", state: "IDLE", http_state: "IDLE",
      http_busy: false, catalog: { fresh: true, devices: 4 }, error: null },
    wake_word: { enabled: true, model: "hey_jarvis" }, last_activation: null, entries,
  };
  let offline = false;
  await page.route("**/api/voice/overview", route => offline
    ? route.fulfill({ status: 503, body: "{}" }) : route.fulfill({ json: sample }));
  const openVoice = async () => {
    await page.getByRole("button", { name: "Открыть меню" }).click();
    const nav = page.getByRole("navigation");
    await expect(nav.getByRole("button").first()).toHaveText("Голос");
    await nav.getByRole("button", { name: "Голос" }).click();
  };
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Устройства", exact: true })).toBeVisible();
  await openVoice();
  await expect(page.getByText(/Команд пока нет/)).toBeVisible();
  await expect(page.getByText("Микрофон отключён · доступны тесты WAV")).toBeVisible();
  const phrase = "Выключи " + "настольную ".repeat(18) + "лампу";
  entries.push({ id: "1", at: new Date().toISOString(), source: "http_wav", text: phrase, code: "ambiguous",
    outcome: "skipped", mode: null, channels: [], intent: { command: null, candidates: ["Кухня", "Спальня"].map((room, i) =>
      ({ intent: "light.turn_off", room, device: String(i), endpoint_id: 1, device_name: "Лампа", endpoint_name: null, parameters: {} })) } });
  await expect(page.getByText("Несколько подходящих каналов")).toBeVisible();
  await expect(page.getByText(/Спальня.*канал 1/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  offline = true;
  await expect(page.getByText(/Показаны последние/)).toBeVisible();
  await expect(page.getByText("«" + phrase + "»")).toBeVisible();
  offline = false;
  await expect(page.getByText(/Показаны последние/)).toHaveCount(0);
  await page.reload();
  await openVoice();
  await expect(page.getByText("«" + phrase + "»")).toBeVisible();
});
