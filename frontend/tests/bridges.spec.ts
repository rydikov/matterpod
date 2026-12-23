import { expect, test } from "@playwright/test";
import type { Device, State } from "../src/api";

test("bridge commissioning, independent cards and bridge removal", async ({ page }) => {
  const bridge = { id: "7", name: "Wiren Board Matter Bridge", available: true };
  const devices: Device[] = [
    {
      id: "7:3", name: "Основной свет", room: "Комната Димы", vendor: "Wiren Board",
      product: "Matter Bridge", available: true, bridge_id: "7", bridge_endpoint_id: 3,
      endpoints: [{ id: 3, name: "Основной свет", kind: "light", on_off: true, power: false,
        brightness: { value: 70, minimum: 1, maximum: 100 },
        color_temperature: { value: 3500, minimum: 2000, maximum: 5000 } }],
    },
    {
      id: "7:4", name: "Подсветка", room: "Комната Димы", vendor: "Wiren Board",
      product: "Matter Bridge", available: true, bridge_id: "7", bridge_endpoint_id: 4,
      endpoints: [{ id: 4, name: "Подсветка", kind: "light", on_off: true, power: false,
        brightness: { value: 45, minimum: 1, maximum: 100 } }],
    },
  ];
  const state: State = {
    status: { mode: "real", connected: true, name: "MatterPod" },
    devices: [], bridges: [], operations: [],
  };
  await page.addInitScript(initial => {
    class TestEventSource extends EventTarget {
      private receive = (event: Event) => this.dispatchEvent(new MessageEvent("state", {
        data: (event as MessageEvent).data,
      }));
      constructor() {
        super();
        window.addEventListener("bridge-test-state", this.receive);
        queueMicrotask(() => this.receive(new MessageEvent("state", { data: JSON.stringify(initial) })));
      }
      close() {
        window.removeEventListener("bridge-test-state", this.receive);
      }
    }
    Object.defineProperty(window, "EventSource", { value: TestEventSource });
  }, state);

  const emitState = () => page.evaluate(next => {
    window.dispatchEvent(new MessageEvent("bridge-test-state", { data: JSON.stringify(next) }));
  }, state);

  await page.route("**/api/commission", async route => {
    const operation = {
      id: "commissioned-bridge", state: "succeeded" as const, message: "Мост подключён",
      bridge_id: "7", device_id: null, created_at: "2026-12-21T08:00:00Z",
    };
    state.devices = devices;
    state.bridges = [bridge];
    state.operations = [operation];
    await route.fulfill({ status: 202, json: operation });
    await emitState();
  });
  await page.route("**/api/devices/7:3/endpoints/3/power", async route => {
    devices[0].endpoints[0].power = route.request().postDataJSON().on;
    await route.fulfill({ json: devices[0] });
    await emitState();
  });
  await page.route("**/api/devices/7:4", async route => {
    expect(route.request().method()).toBe("PATCH");
    Object.assign(devices[1], route.request().postDataJSON());
    await route.fulfill({ json: devices[1] });
    await emitState();
  });
  await page.route("**/api/bridges/7", async route => {
    expect(route.request().method()).toBe("DELETE");
    state.devices = [];
    state.bridges = [];
    await route.fulfill({ json: { removed: "7" } });
    await emitState();
  });
  await page.goto("/devices");
  await page.emulateMedia({ reducedMotion: "reduce" });
  const originalViewport = page.viewportSize()!;
  const connection = page.getByRole("img", { name: "На связи" });
  const theme = page.locator(".theme-control");
  await expect(connection).toBeVisible();
  for (const width of [960, 390]) {
    await page.setViewportSize({ width, height: 968 });
    const dotBox = (await connection.boundingBox())!;
    const themeBox = (await theme.boundingBox())!;
    expect(Math.abs(dotBox.y + dotBox.height / 2 - themeBox.y - themeBox.height / 2)).toBeLessThan(1);
    expect(dotBox.x + dotBox.width).toBeLessThan(themeBox.x);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  }
  await page.setViewportSize(originalViewport);
  await page.getByRole("button", { name: "Добавить устройство" }).click();
  await page.getByRole("textbox", { name: "Matter-код" }).fill("34970112332");
  await page.getByRole("button", { name: "Подключить", exact: true }).click();
  const success = page.getByRole("dialog", { name: "Мост подключён" });
  await expect(success).toContainText("Устройств — 2");
  await expect(success.getByRole("textbox")).toHaveCount(0);
  await success.getByRole("button", { name: "К устройствам" }).click();

  const main = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Основной свет" }) });
  const strip = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "Подсветка" }) });
  await expect(page.getByRole("article")).toHaveCount(2);
  await expect(main).toContainText("Узел 007 · канал 3");
  await expect(strip).toContainText("Узел 007 · канал 4");
  await expect(main.getByRole("slider", { name: "Цветовая температура" })).toBeVisible();
  await expect(strip.getByRole("slider", { name: "Цветовая температура" })).toHaveCount(0);
  await expect(main.locator(".device-icon")).toHaveClass(/\binactive\b/);
  await expect(strip.locator(".device-icon")).toHaveClass(/\binactive\b/);
  await main.getByRole("switch").click();
  await expect(main.getByRole("switch")).toBeChecked();
  await expect(main.locator(".device-icon")).not.toHaveClass(/\binactive\b/);
  await expect(strip.getByRole("switch")).not.toBeChecked();
  await expect(strip.locator(".device-icon")).toHaveClass(/\binactive\b/);
  devices[0].endpoints[0].power = null;
  await emitState();
  await expect(main.getByText("Неизвестно", { exact: true })).toBeVisible();
  await expect(main.locator(".device-icon")).toHaveClass(/\binactive\b/);
  await strip.getByRole("button", { name: "Действия устройства «Подсветка»" }).click();
  await expect(page.getByRole("menuitem", { name: "Удалить" })).toHaveCount(0);
  await page.getByRole("menuitem", { name: "Изменить" }).click();
  const editor = page.getByRole("dialog", { name: "Настройки устройства" });
  await editor.getByRole("textbox", { name: "Название" }).fill("Лента");
  await editor.getByRole("combobox", { name: "Комната" }).fill("Кухня");
  await editor.getByRole("button", { name: "Сохранить" }).click();
  await expect(page.getByRole("heading", { name: "Лента" })).toBeVisible();
  await expect(main).toContainText("Комната Димы");
  await page.getByRole("combobox", { name: "Фильтр по комнате" }).selectOption("Кухня");
  await expect(page.getByRole("article")).toHaveCount(1);
  await expect(page.getByRole("heading", { name: "Лента" })).toBeVisible();

  await page.getByRole("link", { name: "Подключения" }).click();
  const bridges = page.getByRole("region", { name: "Мосты Matter" });
  await expect(bridges).toContainText("Wiren Board Matter Bridge");
  await expect(bridges).toContainText("Устройств — 2");
  await bridges.getByRole("button", { name: "Отключить" }).click();
  const confirmation = page.getByRole("dialog", { name: "Отключить мост" });
  await expect(confirmation).toContainText("Все устройства этого моста");
  await confirmation.getByRole("button", { name: "Отмена" }).click();
  await expect(bridges).toBeVisible();
  await bridges.getByRole("button", { name: "Отключить" }).click();
  await confirmation.getByRole("button", { name: "Да, отключить" }).click();
  await expect(bridges).toHaveCount(0);
  await page.getByRole("link", { name: "Устройства" }).click();
  await expect(page.getByRole("article")).toHaveCount(0);
});
