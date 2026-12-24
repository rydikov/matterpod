import { expect, test } from "@playwright/test";

const light = {
  intent: "light.turn_on", room: "Гостиная", device: "101", endpoint_id: 1,
  device_name: "Орбитальный свет", endpoint_name: "Основной свет", parameters: {},
};

function entry(id: number, text = `Включи свет в гостиной (${id})`) {
  return {
    id: String(id), at: new Date(Date.UTC(2026, 11, 7, 12, id)).toISOString(),
    source: "microphone", text, code: null, outcome: "confirmed", mode: "demo", channels: [],
    intent: { command: light, candidates: [], handler: "hassil", parse_duration_ms: 12 },
  };
}

const roomEntry = {
  ...entry(87, "Выключи весь свет в спальне"),
  outcome: "partial_failure",
  code: "partial_failure",
  channels: [
    { device: "103", device_name: "Ночной спутник", endpoint_id: 1, endpoint_name: "Основной свет", success: true, code: null },
    { device: "105", device_name: "Настольная лампа", endpoint_id: 1, endpoint_name: "Подсветка", success: false, code: "device_unavailable" },
  ],
  intent: {
    command: { ...light, intent: "light.room_off", room: "Спальня", device: null, endpoint_id: null, device_name: null, endpoint_name: null },
    candidates: [], handler: "hassil", parse_duration_ms: 15,
  },
};

function overview(entries: object[]) {
  return {
    status: {
      ready: true, models_ready: true, audio_source: "microphone", state: "IDLE", http_busy: false,
      catalog: { enabled: true, fresh: true, devices: 4 }, gigaedge: { ready: true, error: null },
    },
    wake_word: { enabled: true, model: "Алиса" },
    last_activation: { at: "2026-12-07T14:25:00Z", source: "microphone" },
    entries,
  };
}

test("theme follows the system, remembers a selection and keeps navigation accessible", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.emulateMedia({ colorScheme: "dark", reducedMotion: "reduce" });
  await page.goto("/devices");
  const root = page.locator("html");
  const theme = page.getByRole("combobox", { name: "Цветовая тема" });
  await expect(theme).toHaveValue("system");
  await expect(root).toHaveAttribute("data-theme", "dark");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(root).toHaveAttribute("data-theme", "light");

  await theme.selectOption("dark");
  await page.getByRole("button", { name: "Свернуть панель" }).click();
  const collapse = page.getByRole("button", { name: "Развернуть панель" });
  await expect(collapse).toHaveAttribute("aria-expanded", "false");
  await expect(page.locator(".sidebar")).toHaveCSS("width", "64px");
  await page.reload();
  await expect(root).toHaveAttribute("data-theme", "dark");
  await expect(theme).toHaveValue("dark");
  await expect(collapse).toHaveAttribute("aria-expanded", "false");
  await collapse.press("Enter");
  await expect(page.locator(".sidebar")).toHaveCSS("width", "216px");

  const system = page.getByRole("button", { name: "Система", exact: true });
  await system.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Система MatterPod" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("Matter-контроллер", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();

  await page.setViewportSize({ width: 390, height: 844 });
  const menu = page.getByRole("button", { name: "Открыть меню" });
  await menu.press("Enter");
  await expect(page.getByRole("link", { name: "Устройства", exact: true })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await expect(menu).toBeFocused();
});

test("voice overview and journal show dates with two-digit years and colon-separated times", async ({ page }) => {
  const command = entry(1);
  const data = overview([command]);
  const catalog = { ...data.status.catalog, last_success: "2026-12-07T14:26:12Z" };
  await page.route("**/api/voice/overview", route => route.fulfill({
    json: { ...data, status: { ...data.status, catalog } },
  }));
  await page.goto("/voice");

  await expect(page.getByText(/^Последняя: \d{2}\.12\.26 \d{2}:\d{2}:00 · Микрофон$/)).toBeVisible();
  await expect(page.getByText(/^Обновлён \d{2}\.12\.26 \d{2}:\d{2}:12$/)).toBeVisible();
  const journalTime = page.getByRole("article").getByRole("time");
  await expect(journalTime).toHaveText(/^\d{2}\.12\.26 \d{2}:\d{2}:00$/);
  await expect(journalTime).toHaveAttribute("datetime", command.at);
});

test("voice overview shows satellite availability and opens the registry", async ({ page }) => {
  const satellites = ["online", "offline", "pending"].map((status, index) => ({
    id: String(index), name: `Демо-сателлит ${index}`, room: "Кухня", status,
    room_valid: true, last_seen_at: status === "pending" ? null : "2026-12-07T14:25:00Z",
  }));
  let unavailable = false;
  await page.route("**/api/voice/overview", route => route.fulfill({ json: overview([]) }));
  await page.route("**/api/satellites", route => unavailable
    ? route.fulfill({ status: 503, json: {} })
    : route.fulfill({ json: { rooms: ["Кухня"], satellites } }));
  await page.goto("/voice");

  const summary = page.getByRole("region", { name: "Сателлиты", exact: true });
  await expect(summary.getByText("В сети: 1 из 3", { exact: true })).toBeVisible();
  satellites[1].status = "online";
  await expect(summary.getByText("В сети: 2 из 3", { exact: true })).toBeVisible();
  unavailable = true;
  await expect(summary.getByText("Показаны последние данные")).toBeVisible();
  await expect(summary.getByText("В сети: 2 из 3", { exact: true })).toBeVisible();

  satellites.length = 0;
  unavailable = false;
  await expect(summary.getByText("Сателлитов пока нет", { exact: true })).toBeVisible();
  await expect(summary.getByText("Показаны последние данные")).toBeHidden();
  await summary.getByRole("link", { name: "Открыть список сателлитов" }).click();
  await expect(page).toHaveURL(/\/satellites$/);
  await expect(page.getByRole("heading", { name: "Сателлиты", exact: true })).toBeVisible();
});

test("journal uses page scrolling and keeps the reader's position while its entries update", async ({ page }) => {
  const entries: object[] = Array.from({ length: 100 }, (_, index) => index === 86 ? roomEntry : entry(index + 1));
  await page.route("**/api/voice/overview", route => route.fulfill({ json: overview(entries) }));
  await page.goto("/voice");
  const journal = page.getByRole("list", { name: "История голосовых команд" });
  const cards = journal.getByRole("article");
  await expect(cards).toHaveCount(100);
  await expect(journal).toHaveCSS("overflow-y", "visible");
  await expect(journal).toHaveCSS("max-height", "none");
  const group = cards.filter({ hasText: "Выключи весь свет в спальне" });
  await group.getByText("Результаты по каналам", { exact: false }).click();
  await expect(group.getByText("Устройство недоступно", { exact: true })).toBeVisible();
  const viewportTop = () => group.evaluate(element => element.getBoundingClientRect().top);
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(0);
  const before = await viewportTop();

  entries.shift();
  entries.push(entry(101));
  await expect(cards.first()).toHaveAccessibleName("«Включи свет в гостиной (101)»");
  await expect(cards).toHaveCount(100);
  expect(Math.abs(await viewportTop() - before)).toBeLessThan(2);
  await expect(group.getByText("Устройство недоступно", { exact: true })).toBeVisible();
});

test("journal expands GigaEdge calls and shows why they were skipped", async ({ page }) => {
  const skipped = {
    ...entry(89, "Выключи весь свет в доме"),
    outcome: "skipped",
    code: "gigaedge_incomplete",
    intent: { ...entry(89).intent, command: null, handler: "gigaedge", code: "gigaedge_incomplete" },
    gigaedge_diagnostics: [{
      clause: null,
      expected_calls: 1,
      calls: ["light_0", "light_1"].map(device_id => ({
        call: { name: "set_device_parameter", arguments: { device_id, parameter_name: "on_off", value: false } },
        device_name: "Люстра", endpoint_name: "Основной свет", room: "Гостиная", decision: null,
      })),
    }],
  };
  const error = {
    ...skipped,
    id: "90",
    text: "Погаси торшер",
    gigaedge_diagnostics: [{ clause: null, expected_calls: 1, calls: null }],
  };
  const batch = skipped.gigaedge_diagnostics[0]!;
  const partiallyAccepted = {
    ...skipped,
    id: "91",
    text: "Погаси люстру",
    outcome: "partial_failure",
    code: "partial_failure",
    gigaedge_diagnostics: [{
      ...batch,
      calls: batch.calls.map((call, index) => ({ ...call, decision: index === 0 ? "accepted" : "target_mismatch" })),
    }],
  };
  const reply = "Я управляю умным домом. Какое устройство хотите включить?";
  const textOnly = {
    ...skipped,
    id: "92",
    text: "Какая сегодня погода?",
    gigaedge_diagnostics: [{ clause: null, expected_calls: 1, calls: [], text: reply }],
  };
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/voice/overview", route => route.fulfill({
    json: overview([entry(88), skipped, error, partiallyAccepted, textOnly]),
  }));
  await page.goto("/voice");

  const card = page.getByRole("article", { name: "«Выключи весь свет в доме»" });
  const summary = card.getByText("Диагностика GigaEdge", { exact: true });
  await expect(card.getByText("light_0", { exact: false })).toBeHidden();
  await summary.click();
  await expect(card.getByText("Вызовов от модели — 2, ожидалось — 1. Список пропущен.")).toBeVisible();
  await expect(card.getByText("light_0", { exact: false })).toContainText('"value": false');
  await expect(card.getByText("light_1", { exact: false })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);

  const errorCard = page.getByRole("article", { name: "«Погаси торшер»" });
  await errorCard.getByText("Диагностика GigaEdge", { exact: true }).click();
  await expect(errorCard.locator("details").getByText("Модель не завершила разбор", { exact: true })).toBeVisible();
  const partialCard = page.getByRole("article", { name: "«Погаси люстру»" });
  await partialCard.getByText("Диагностика GigaEdge", { exact: true }).click();
  await expect(partialCard.getByText("Вызовов от модели — 2, ожидалось — 1. Принято — 1.")).toBeVisible();
  await expect(page.getByRole("article", { name: /88/ }).getByText("Диагностика GigaEdge")).toHaveCount(0);
  const replyCard = page.getByRole("article", { name: "«Какая сегодня погода?»" });
  await replyCard.getByText("Диагностика GigaEdge", { exact: true }).click();
  await expect(replyCard.getByText("Реплика пользователю", { exact: true })).toBeVisible();
  await expect(replyCard.getByText(reply, { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test("capture all sections in light and dark themes on desktop and mobile", async ({ page, request }, testInfo) => {
  const operation = await request.post("/api/commission", { data: { code: "00000000000" } });
  expect(operation.status()).toBe(202);
  const { id } = await operation.json();
  await expect.poll(async () => {
    const response = await request.get(`/api/operations/${id}`);
    return (await response.json()).state;
  }).toBe("failed");
  const recent = {
    ...entry(88, "Алиса, включи свет в гостиной"),
    intent: { ...entry(88).intent, handler: "gigaedge", parse_duration_ms: 327 },
  };
  await page.route("**/api/voice/overview", route => route.fulfill({ json: overview([
    entry(86, "Включи орбитальный свет"), roomEntry, recent,
  ]) }));
  const satellites = ["online", "offline", "pending"].map((status, index) => ({
    id: String(index), name: `Демо-сателлит ${index + 1}`, room: "Кухня", status,
    room_valid: true, last_seen_at: status === "pending" ? null : "2026-12-07T14:25:00Z",
  }));
  await page.route("**/api/satellites", route => route.fulfill({ json: { rooms: ["Кухня"], satellites } }));
  await page.route("**/api/satellites/*/key", route => route.fulfill({ json: { static_key: "a".repeat(43) } }));
  const sections = [
    { slug: "voice", title: "Голос" },
    { slug: "devices", title: "Устройства" },
    { slug: "satellites", title: "Сателлиты" },
    { slug: "history", title: "Журнал подключений" },
  ];
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const [width, height] of [[1920, 1080], [1440, 1000], [390, 844], [320, 844]]) {
    await page.setViewportSize({ width, height });
    for (const theme of ["light", "dark"]) {
      for (const { slug, title } of sections) {
        if ((width === 320 || width === 1920) && slug !== "devices" && slug !== "satellites") continue;
        await page.goto(`/${slug}`);
        await expect(page.getByRole("heading", { level: 1, name: title })).toBeVisible();
        await page.getByRole("combobox", { name: "Цветовая тема" }).selectOption(theme);
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        const connection = page.locator(".topbar-status");
        await expect(connection.getByRole("img", { name: "На связи" })).toBeVisible();
        await expect(connection).toHaveText("");
        if (slug === "voice") await expect(page.getByText("Алиса, включи свет в гостиной", { exact: false })).toBeVisible();
        if (slug === "devices") {
          await expect(page.getByRole("region", { name: "Состояние устройств" })).toHaveCount(0);
          const lamp = page.getByRole("article").filter({
            has: page.getByRole("heading", { name: "Орбитальный свет", exact: true }),
          });
          await expect(lamp.locator(".card-top .device-room")).toHaveText("Гостиная");
          await expect(lamp.getByText("Освещение", { exact: true })).toHaveCount(0);
          const icon = lamp.locator(".device-icon");
          await expect(icon).toHaveCSS("height", "46px");
          await expect(lamp.locator(".device-identity")).toHaveCSS("gap", "16px");
          await expect(icon).toHaveCSS("color", theme === "dark" ? "rgb(217, 164, 65)" : "rgb(103, 66, 150)");
          if (width === 1440) {
            const iconBox = (await icon.boundingBox())!;
            const nameBox = (await lamp.locator(".device-name").boundingBox())!;
            expect(Math.abs(iconBox.height - nameBox.height)).toBeLessThan(1);
          }
          const outlet = page.getByRole("article").filter({
            has: page.getByRole("heading", { name: "Рабочая станция", exact: true }),
          });
          await expect(outlet.locator(".device-icon")).toHaveCSS("color",
            theme === "dark" ? "rgb(161, 165, 174)" : "rgb(98, 89, 112)");
          const indicator = lamp.getByRole("img", { name: "В сети" });
          await expect(indicator).toBeVisible();
          await expect(indicator.locator(".status-dot")).toHaveCSS("background-color",
            theme === "dark" ? "rgb(100, 198, 156)" : "rgb(38, 95, 69)");
          await expect(lamp.locator(".card-top .badge")).toHaveCount(0);
          const status = (await indicator.locator(".status-dot").boundingBox())!;
          const card = (await lamp.boundingBox())!;
          const actions = (await lamp.locator(".card-actions").boundingBox())!;
          expect(Math.abs(status.y + status.height / 2 - card.y - 15)).toBeLessThan(1);
          expect(Math.abs(card.x + card.width - status.x - status.width / 2 - 15)).toBeLessThan(1);
          expect(status.y + status.height).toBeLessThan(actions.y);
          await expect(lamp.locator(".card-controls")).toHaveCSS("border-top-width", "0px");
          const sensor = page.getByRole("article").filter({
            has: page.getByRole("heading", { name: "Климатический сенсор", exact: true }),
          });
          await expect(sensor.getByRole("img", { name: "Не в сети" }).locator(".status-dot")).toHaveCSS(
            "background-color", theme === "dark" ? "rgb(217, 164, 65)" : "rgb(128, 73, 19)");
          await expect(sensor.locator(".device-icon")).toHaveCSS("color",
            theme === "dark" ? "rgb(217, 164, 65)" : "rgb(128, 73, 19)");
          if (width === 320) {
            await page.evaluate(() => document.fonts.ready);
            const lines = await sensor.locator(".device-title").evaluate(element => {
              const range = document.createRange();
              range.setStart(element.firstChild!, 0);
              range.setEnd(element.firstChild!, "Климатический".length);
              return range.getClientRects().length;
            });
            expect(lines).toBe(1);
          }
          const columns = await lamp.evaluate(element =>
            getComputedStyle(element.parentElement!).gridTemplateColumns.split(" ").length);
          expect(columns).toBe(width === 1920 ? 4 : width === 1440 ? 3 : 1);
        }
        if (slug === "satellites") {
          await expect(page.locator(".satellite-key-text")).toHaveCount(3);
          await expect(page.locator(".satellite-header .badge")).toHaveCount(0);
          const columns = await page.locator(".satellite-card").first().evaluate(element =>
            getComputedStyle(element.parentElement!).gridTemplateColumns.split(" ").length);
          expect(columns).toBe(width === 1920 ? 3 : width === 1440 ? 2 : 1);
          const satellite = page.locator(".satellite-card").first();
          const card = (await satellite.boundingBox())!;
          const status = (await satellite.locator(".card-status .status-dot").boundingBox())!;
          expect(Math.abs(status.y + status.height / 2 - card.y - 15)).toBeLessThan(1);
          expect(Math.abs(card.x + card.width - status.x - status.width / 2 - 15)).toBeLessThan(1);
          for (const [label, darkColor, lightColor] of [
            ["В сети", "rgb(100, 198, 156)", "rgb(38, 95, 69)"],
            ["Не в сети", "rgb(217, 164, 65)", "rgb(128, 73, 19)"],
            ["Ожидает подключения", "rgb(161, 165, 174)", "rgb(98, 89, 112)"],
          ]) {
            await expect(page.getByRole("img", { name: label, exact: true }).locator(".status-dot"))
              .toHaveCSS("background-color", theme === "dark" ? darkColor : lightColor);
          }
        }
        if (slug === "history") await expect(page.getByText("Ошибка подключения", { exact: true }).first()).toBeVisible();
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
        await page.screenshot({ path: testInfo.outputPath(`${slug}-${theme}-${width}.png`), fullPage: true });
      }
    }
  }
});
