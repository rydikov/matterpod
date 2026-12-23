import { expect, test } from "@playwright/test";

test("demo temperature light supports both controls and remembers values", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/devices");
  const card = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Северное сияние" }) });
  const brightness = card.getByRole("slider", { name: "Яркость" });
  const temperature = card.getByRole("slider", { name: "Цветовая температура" });
  const lightCommands: object[] = [];
  page.on("request", request => {
    if (request.method() === "POST" && request.url().endsWith("/light")) {
      lightCommands.push(request.postDataJSON());
    }
  });
  await expect(card.getByRole("button", { name: /Применить/ })).toHaveCount(0);
  await expect(brightness).toHaveValue("65");
  await expect(temperature).toHaveValue("3000");
  const stateLabel = card.getByText("Состояние", { exact: true });
  for (const property of ["font-family", "font-size", "font-weight", "color"]) {
    const value = await stateLabel.evaluate((element, name) => getComputedStyle(element).getPropertyValue(name), property);
    await expect(card.getByText("Яркость", { exact: true })).toHaveCSS(property, value);
    await expect(card.getByText("Цветовая температура", { exact: true })).toHaveCSS(property, value);
  }

  await brightness.scrollIntoViewIfNeeded();
  const { x, y, width, height } = (await brightness.boundingBox())!;
  await page.mouse.move(x + width / 2, y + height / 2);
  await page.mouse.down();
  await page.mouse.move(x + width - 2, y + height / 2, { steps: 5 });
  await expect(brightness).toHaveValue("100");
  await expect(card.locator("output").first()).toHaveText("100 %");
  expect(lightCommands).toEqual([]);
  await page.mouse.move(x + width - 2, y - 20);
  await page.mouse.up();
  await expect.poll(() => lightCommands).toEqual([{ setting: "brightness", value: 100 }]);

  await expect(temperature).toBeEnabled();
  await temperature.press("End");
  await expect.poll(() => lightCommands).toEqual([
    { setting: "brightness", value: 100 },
    { setting: "color_temperature", value: 6500 },
  ]);
  await expect(brightness).toBeEnabled();
  await page.reload();
  await expect(page.locator(".topbar-connection .demo-banner")).toHaveText("Виртуальные устройства");
  await expect(brightness).toHaveValue("100");
  await expect(temperature).toHaveValue("6500");
  await expect(card.getByRole("switch")).not.toBeChecked();
  await expect(page.getByRole("article").getByText(/^(Включено|Выключено)$/)).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test("desktop: commissioning, editing, two-browser sync and removal", async ({
  page,
  context,
}, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.goto("/devices");
  const demoBanner = page.locator(".topbar-connection .demo-banner");
  await expect(demoBanner).toBeVisible();
  await expect(demoBanner).toHaveText("Виртуальные устройства");
  await expect(demoBanner.locator("svg")).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Орбитальный свет" }),
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("desktop.png"),
    fullPage: true,
  });
  await page.locator(".device-toolbar-actions")
    .getByRole("button", { name: "Добавить устройство", exact: true })
    .click();
  const code = page.getByRole("textbox", { name: "Matter-код", exact: true });
  await page
    .getByRole("button", { name: "3497-011-2332", exact: true })
    .click();
  await expect(code).toHaveValue("3497-011-2332");
  await code.fill("invalid");
  await page.getByRole("button", { name: "Подключить", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText(
    "Проверьте введённые данные",
  );
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.evaluate(() => navigator.clipboard.writeText("34970112332"));
  await code.selectText();
  await code.press("ControlOrMeta+V");
  await expect(code).toHaveValue("3497-011-2332");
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
  await second.goto("/devices");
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
  const actions = page.getByRole("button", { name: "Действия устройства «Тестовая лампа»" });
  const menu = page.getByRole("menu");
  const edit = menu.getByRole("menuitem", { name: "Изменить" });
  await actions.press("Enter");
  await expect(edit).toBeFocused();
  await edit.press("Enter");
  const editor = page.getByRole("dialog", { name: "Настройки устройства" });
  await expect(editor.getByRole("button", { name: /Удалить/ })).toHaveCount(0);
  await editor.getByRole("combobox", { name: "Комната", exact: true }).fill("Лаборатория");
  await editor.getByRole("button", { name: "Сохранить", exact: true }).click();
  await expect(editor).toBeHidden();
  await expect(actions).toBeFocused();
  await expect(second.getByRole("article").filter({ hasText: "Тестовая лампа" })).toContainText("Лаборатория");

  const remove = menu.getByRole("menuitem", { name: "Удалить" });
  const confirmation = page.getByRole("dialog", { name: "Удалить устройство" });
  await actions.click();
  await remove.click();
  await expect(confirmation).toContainText("Тестовая лампа");
  await confirmation.getByRole("button", { name: "Отмена" }).click();
  await expect(actions).toBeFocused();
  await expect(second.getByRole("heading", { name: "Тестовая лампа" })).toBeVisible();

  await actions.click();
  await remove.click();
  await confirmation.getByRole("button", { name: "Да, удалить", exact: true }).click();
  await expect(
    second.getByRole("heading", { name: "Тестовая лампа" }),
  ).toHaveCount(0);
  await expect(page.getByRole("textbox", { name: "Поиск устройств" })).toBeFocused();
  await second.close();
  expect(errors).toEqual([]);
});

test("background operation survives closing the dialog and page reload", async ({
  page,
}) => {
  await page.goto("/devices");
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
  await page.getByRole("button", { name: "Действия устройства «Новый свет»" }).click();
  await page.getByRole("menuitem", { name: "Удалить" }).click();
  await page.getByRole("dialog", { name: "Удалить устройство" })
    .getByRole("button", { name: "Да, удалить", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Новый свет", exact: true }),
  ).toHaveCount(0);
});

test("mobile: navigation, filters, offline state and pairing failure", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/devices");
  await expect(
    page.getByRole("heading", { name: "Орбитальный свет" }),
  ).toBeVisible();
  const actions = page.getByRole("button", { name: "Действия устройства «Орбитальный свет»" });
  await actions.click();
  await expect(page.getByRole("menu").getByRole("menuitem")).toHaveCount(2);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    390,
  );
  await page.keyboard.press("Escape");
  await expect(page.getByRole("menu")).toBeHidden();
  await expect(actions).toBeFocused();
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
  const nav = page.getByRole("navigation");
  await expect(nav.getByRole("link", { name: "Комнаты", exact: true })).toHaveCount(0);
  await nav.getByRole("link", { name: /^Устройства/ }).click();
  await page.getByRole("button", { name: "Все устройства", exact: true }).click();
  await page.getByRole("combobox", { name: "Фильтр по комнате" }).selectOption("Кабинет");
  await expect(
    page.getByRole("heading", { name: "Рабочая станция" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Орбитальный свет" }),
  ).toHaveCount(0);
  await page.locator(".device-toolbar-actions")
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
      http_busy: false, catalog: { fresh: true, devices: 4, rooms: ["Гостиная", "Кабинет", "Кухня", "Спальня"] },
      gigaedge: { ready: true, error: null }, error: null },
    wake_word: { enabled: true, model: "Алиса" }, last_activation: null, entries,
  };
  let offline = false;
  await page.route("**/api/voice/overview", route => offline
    ? route.fulfill({ status: 503, body: "{}" }) : route.fulfill({ json: sample }));
  await page.goto("/");
  await expect(page).toHaveURL(/\/voice$/);
  await expect(page.getByText("Комнаты: Гостиная, Кабинет, Кухня, Спальня", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Голос", exact: true })).toBeVisible();
  await expect(page.getByText(/Команд пока нет/)).toBeVisible();
  await expect(page.getByText("Микрофон отключён · доступны тесты WAV")).toBeVisible();
  const attempt = (text: string) => page.getByRole("article", { name: `«${text}»`, exact: true });
  const phrase = "Выключи " + "настольную ".repeat(18) + "лампу";
  entries.push({ id: "1", at: new Date().toISOString(), source: "http_wav", text: phrase, code: "ambiguous",
    outcome: "skipped", mode: null, channels: [], intent: { command: null, candidates: ["Кухня", "Спальня"].map((room, i) =>
      ({ intent: "light.turn_off", room, device: String(i), endpoint_id: 1, device_name: "Лампа", endpoint_name: null, parameters: {} })) } });
  await expect(page.getByText("Несколько подходящих каналов")).toBeVisible();
  const candidates = attempt(phrase).getByText("Подходящие устройства (2)", { exact: true });
  await expect(attempt(phrase).getByText("Канал 1 · Спальня")).toBeHidden();
  await candidates.press("Enter");
  await expect(attempt(phrase).getByText("Канал 1 · Спальня")).toBeVisible();
  const lamp = { intent: "light.turn_on", room: "Кухня", device: "101", endpoint_id: 1,
    device_name: "Люстра", endpoint_name: "Основной свет", parameters: {} };
  entries.push({ id: "2", at: new Date().toISOString(), source: "http_wav", text: "Две лампы", code: null,
    outcome: "partial_failure", mode: "demo", channels: [], intent: { command: null, candidates: [], handler: "gigaedge",
      parse_duration_ms: 987.3, actions: [
        { command: { ...lamp, intent: "light.turn_off" },
          candidates: [], outcome: "confirmed", code: null },
        { command: null, candidates: [], outcome: "skipped", code: "unknown_endpoint" },
      ] } });
  entries.push({ id: "3", at: new Date().toISOString(), source: "microphone", text: "Включи люстру", code: null,
    outcome: "confirmed", mode: "demo", channels: [], intent: { command: lamp, candidates: [], handler: "hassil",
      parse_duration_ms: 10 } });
  const roomCommand = { ...lamp, intent: "light.room_off", device: null, device_name: null, endpoint_id: null, endpoint_name: null };
  const longName = "НастольныйСветильник".repeat(8);
  entries.push({ id: "4", at: new Date().toISOString(), source: "microphone", text: "Выключи весь свет на кухне",
    code: "partial_failure", outcome: "partial_failure", mode: "demo",
    intent: { command: roomCommand, candidates: [], handler: "hassil", parse_duration_ms: 1 },
    channels: [
      { device: "101", endpoint_id: 1, device_name: "Люстра", endpoint_name: "Основной свет", success: true, code: null },
      { device: "101", endpoint_id: 2, device_name: "Люстра", endpoint_name: "Подсветка", success: true, code: null },
      { device: "102", endpoint_id: 1, device_name: "Торшер", endpoint_name: "Чтение", success: false, code: "device_unavailable" },
      { device: "103", endpoint_id: 1, device_name: longName, success: true, code: null },
      { device: "104", endpoint_id: 3, success: false, code: "command_timeout" },
    ] });
  entries.push({ id: "5", at: new Date().toISOString(), source: "http_wav", text: null, code: "no_speech",
    outcome: "skipped", mode: null, channels: [], intent: null });
  entries.push({ id: "6", at: new Date().toISOString(), source: "http_wav", text: "Хочу включить люстру", code: null,
    outcome: "diagnostic", mode: null, channels: [],
    intent: { command: lamp, candidates: [], handler: "gigaedge" } });

  const journal = page.getByRole("list", { name: "История голосовых команд" });
  const cards = journal.getByRole("article");
  await expect(cards.first()).toHaveAccessibleName("«Хочу включить люстру»");
  await expect(cards.last()).toHaveAccessibleName(`«${phrase}»`);
  await expect(journal).toHaveCSS("overflow-y", "visible");

  await expect(page.getByText("GigaEdge · готова")).toBeVisible();
  const batch = attempt("Две лампы");
  await expect(batch.getByText("GigaEdge", { exact: true })).toBeVisible();
  await expect(batch.getByText("987 мс")).toBeVisible();
  const completed = batch.locator(".voice-action").first();
  for (const text of ["Выключить", "Люстра", "Кухня", "Выполнено"]) {
    await expect(completed.getByText(text, { exact: true })).toBeVisible();
  }
  await expect(batch.getByText("Канал отсутствует в каталоге")).toBeVisible();
  await expect(batch.getByText("Пропущено", { exact: true })).toBeVisible();

  const single = attempt("Включи люстру");
  await expect(single.getByText("Hassil")).toBeVisible();
  await expect(single.getByText("Основной свет", { exact: true })).toBeVisible();
  await expect(single.getByText("Кухня", { exact: true })).toBeVisible();

  const group = attempt("Выключи весь свет на кухне");
  await expect(group.getByText(`Люстра, Торшер, ${longName} и ещё 1`)).toBeVisible();
  await expect(group.getByText("Выполнено 3 из 5")).toBeVisible();
  await expect(group.getByText("Узел 104")).toBeHidden();
  await group.locator("summary").press("Enter");
  await expect(group.getByText("Устройство недоступно")).toBeVisible();
  await expect(group.getByText("Узел 104")).toBeVisible();
  await expect(group.getByText("Канал 3", { exact: true })).toBeVisible();
  await expect(group.getByText("Нет подтверждения")).toBeVisible();

  const noSpeech = page.getByRole("article", { name: "Речь не обнаружена", exact: true });
  await expect(noSpeech.getByText("Пропущено", { exact: true })).toBeVisible();
  await expect(noSpeech.getByText("Разбор", { exact: true })).toHaveCount(0);
  await expect(attempt("Хочу включить люстру").getByText("Предложено")).toBeVisible();
  const parser = page.getByRole("combobox", { name: "Разборщик", exact: true });
  await expect(parser).toBeHidden();
  await page.getByRole("button", { name: "Фильтры", exact: true }).click();
  await parser.selectOption("gigaedge");
  await expect(cards).toHaveCount(2);
  await page.getByRole("combobox", { name: "Исход команды" }).selectOption("partial_failure");
  await expect(cards).toHaveCount(1);
  await expect(cards.first()).toHaveAccessibleName("«Две лампы»");
  const query = page.getByRole("searchbox", { name: "Поиск по журналу" });
  await query.fill("Гостиная");
  await expect(page.getByText("По этим фильтрам ничего не найдено.")).toBeVisible();
  await page.getByRole("button", { name: "Сбросить", exact: true }).click();
  await query.fill("кухня люстра");
  await expect(cards).toHaveCount(4);
  await page.getByRole("button", { name: "Сбросить", exact: true }).click();
  await expect(cards).toHaveCount(6);
  expect(await journal.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  offline = true;
  await expect(page.getByText(/Показаны последние/)).toBeVisible();
  await expect(page.getByText("«" + phrase + "»")).toBeVisible();
  offline = false;
  await expect(page.getByText(/Показаны последние/)).toHaveCount(0);
  await page.reload();
  await expect(cards.first()).toHaveAccessibleName("«Хочу включить люстру»");
});

test("tab URLs support deep links, reload and browser history", async ({ page }) => {
  const nav = page.getByRole("navigation");
  await page.goto("/");
  await expect(page).toHaveURL(/\/voice$/);
  await expect(nav.getByRole("link").first()).toHaveAttribute("aria-current", "page");
  for (const [slug, title] of [["devices", "Устройства"], ["history", "Журнал подключений"]]) {
    await nav.locator(`a[href="/${slug}"]`).click();
    await expect(page).toHaveURL(new RegExp("/" + slug + "$"));
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
    await expect(nav.locator("[aria-current=page]")).toHaveAttribute("href", "/" + slug);
  }
  await page.goBack();
  await expect(page.getByRole("heading", { level: 1, name: "Устройства" })).toBeVisible();
  await page.goForward();
  await expect(page.getByRole("heading", { level: 1, name: "Журнал подключений" })).toBeVisible();
  await page.goto("/rooms/?from=bookmark#filters");
  await expect(page).toHaveURL(/\/devices\?from=bookmark#filters$/);
  await expect(nav.locator("[aria-current=page]")).toHaveAttribute("href", "/devices");
});
