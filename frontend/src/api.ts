export type LightSettingName = "brightness" | "color_temperature";
export type LightSetting = { value: number | null; minimum: number; maximum: number };

export type Endpoint = {
  id: number;
  name: string;
  kind: "light" | "outlet" | "switch" | "sensor" | "other";
  on_off: boolean;
  power: boolean | null;
  brightness?: LightSetting | null;
  color_temperature?: LightSetting | null;
};
export type Device = {
  id: string;
  name: string;
  room: string;
  vendor: string;
  product: string;
  available: boolean;
  endpoints: Endpoint[];
  bridge_id?: string | null;
  bridge_endpoint_id?: number | null;
};
export type Bridge = {
  id: string;
  name: string;
  available: boolean;
};
export type Operation = {
  id: string;
  state: "pending" | "succeeded" | "failed" | "uncertain";
  message: string;
  device_id: string | null;
  bridge_id?: string | null;
  created_at: string;
};
export type State = {
  status: { mode: "real" | "demo"; connected: boolean; name: string };
  devices: Device[];
  bridges?: Bridge[];
  operations: Operation[];
};

export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 35000);
  try {
    const response = await fetch(`/api${path}`, {
      method,
      signal: controller.signal,
      headers:
        body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok)
      throw new Error(
        typeof data.detail === "string"
          ? data.detail
          : "Не удалось выполнить запрос.",
      );
    return data;
  } catch (error) {
    if (
      error instanceof TypeError ||
      (error instanceof DOMException && error.name === "AbortError")
    ) {
      throw new Error("Нет ответа от MatterPod. Проверьте соединение.");
    }
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}
