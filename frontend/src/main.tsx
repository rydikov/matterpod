import React, { useEffect, useId, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  AudioLines,
  Box,
  Check,
  CheckCheck,
  ChevronDown,
  CircleHelp,
  Command,
  Layers3,
  Lightbulb,
  LoaderCircle,
  LockKeyhole,
  MapPin,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  Plug,
  Plus,
  Radio,
  Search,
  Settings2,
  ShieldCheck,
  Thermometer,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import "@fontsource-variable/inter";
import "@fontsource/space-grotesk/latin-600.css";
import {
  api,
  type Bridge,
  type Device,
  type Endpoint,
  type LightSetting,
  type LightSettingName,
  type Operation,
  type State,
} from "./api";
import VoiceView from "./VoiceView";
import SatellitesView, { useSatelliteRegistry } from "./SatellitesView";
import { Badge, CardActions, Modal, ThemeControl, type CardAction, type Tone } from "./ui";
import "./styles.css";

const viewLabels = { voice: "Голос", devices: "Устройства", satellites: "Сателлиты", history: "Подключения" };
type View = keyof typeof viewLabels;
const tabs = { voice: AudioLines, devices: Layers3, satellites: Radio, history: Activity };
const operationStatuses = {
  pending: { label: "Подключаем устройство", tone: "accent" },
  succeeded: { label: "Подключено", tone: "success" },
  failed: { label: "Ошибка подключения", tone: "danger" },
  uncertain: { label: "Не подтверждено", tone: "warning" },
} satisfies Record<Operation["state"], { label: string; tone: Tone }>;

function locationView(): View {
  const slug = window.location.pathname.replace(/^\/|\/$/g, "");
  if (slug === "rooms") return "devices";
  return Object.hasOwn(viewLabels, slug) ? slug as View : "voice";
}
const kindLabels = {
  light: "Освещение",
  outlet: "Розетка",
  switch: "Выключатель",
  sensor: "Сенсор",
  other: "Matter-устройство",
};
const message = (error: unknown) =>
  error instanceof Error ? error.message : "Не удалось выполнить действие.";
const time = (value: string) =>
  new Date(value).toLocaleString("ru-RU", {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });

function DeviceIcon({
  kind,
  size = 25,
}: {
  kind: Endpoint["kind"];
  size?: number;
}) {
  const Icon =
    kind === "light"
      ? Lightbulb
      : kind === "outlet"
        ? Plug
        : kind === "sensor"
          ? Thermometer
          : kind === "switch"
            ? Command
            : Box;
  return <Icon size={size} strokeWidth={1.5} />;
}

type ChannelCommand = { on: boolean } | { setting: LightSettingName; value: number };

function LightControl({ label, unit, setting, disabled, onCommit }: {
  label: string; unit: string; setting: LightSetting; disabled: boolean;
  onCommit: (value: number) => Promise<void>;
}) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState<number | null>(null);
  const value = draft ?? setting.value;
  const selected = Math.max(setting.minimum, Math.min(setting.maximum, value ?? setting.minimum));

  useEffect(() => {
    const slider = input.current;
    if (!slider) return;

    // The native change event fires when the user commits a value. React's onChange previews it during the drag.
    const commit = async () => {
      const next = slider.valueAsNumber;
      if (!disabled && next !== setting.value) await onCommit(next);
      setDraft(null);
    };
    slider.addEventListener("change", commit);
    return () => slider.removeEventListener("change", commit);
  }, [disabled, onCommit, setting.value]);

  return <div className="light-control">
    <label htmlFor={id}>{label}</label>
    <output htmlFor={id}>{value === null ? "—" : `${selected} ${unit}`}</output>
    <input ref={input} id={id} type="range" min={setting.minimum} max={setting.maximum} value={selected}
      disabled={disabled} onChange={event => {
        const next = event.currentTarget.valueAsNumber;
        setDraft(next === setting.value ? null : next);
      }} />
  </div>;
}

function DeviceCard({
  device,
  canControl,
  busy,
  onControl,
  onAction,
}: {
  device: Device;
  canControl: boolean;
  busy: Record<string, boolean>;
  onControl: (d: Device, ep: Endpoint, command: ChannelCommand) => Promise<void>;
  onAction: (action: CardAction) => void;
}) {
  const cardId = useId();
  const controls = device.endpoints.filter((ep) => ep.on_off || ep.brightness || ep.color_temperature);
  const primary = controls[0] ?? device.endpoints[0];
  const kind = primary?.kind || "other";
  return (
    <article className="device-card">
      <div className="card-top">
        <div className={`device-icon ${kind}`} aria-hidden="true">
          <DeviceIcon kind={kind} size={21} />
        </div>
        <div className="device-identity">
          <h2><button className="device-title" onClick={() => onAction("edit")}>{device.name}</button></h2>
          <span>{kindLabels[kind]}</span>
        </div>
        <CardActions label={`Действия устройства «${device.name}»`} canDelete={canControl}
          showDelete={!device.bridge_id} onSelect={onAction} />
      </div>
      <div className="device-meta">
        <span className="device-room">{device.room}</span>
        <Badge tone={device.available ? "success" : "warning"} dot>
          {device.available ? "В сети" : "Не в сети"}
        </Badge>
      </div>
      <div className="card-controls">
        {controls.map((ep) => {
          const powerUnknown = ep.on_off && device.available && ep.power === null;
          const powerStatusId = powerUnknown ? `${cardId}-${ep.id}` : undefined;
          const pending = busy[`${device.id}/${ep.id}`];
          const disabled = !canControl || !device.available || pending;
          return (
            <div className="device-channel" key={ep.id}>
              <div className="endpoint-control">
                <div className="endpoint-label">
                  {ep.on_off && device.endpoints.length === 1
                    ? <span>Состояние</span>
                    : (!device.bridge_id || device.endpoints.length > 1 || ep.name !== device.name) && <span>{ep.name}</span>}
                  {powerUnknown && <span id={powerStatusId} className="power-label">Неизвестно</span>}
                </div>
                {ep.on_off && (
                  <button type="button" role="switch" aria-checked={ep.power === true}
                    aria-describedby={powerStatusId}
                    aria-label={`${device.name}: ${ep.name}`} className={`toggle ${ep.power ? "active" : ""}`}
                    disabled={disabled} onClick={() => void onControl(device, ep, { on: !ep.power })}>
                    <span>{pending && <LoaderCircle size={13} className="spin" />}</span>
                  </button>
                )}
              </div>
              {ep.brightness && <LightControl label="Яркость" unit="%" setting={ep.brightness} disabled={disabled}
                onCommit={value => onControl(device, ep, { setting: "brightness", value })} />}
              {ep.color_temperature && <LightControl label="Цветовая температура" unit="К" setting={ep.color_temperature} disabled={disabled}
                onCommit={value => onControl(device, ep, { setting: "color_temperature", value })} />}
            </div>
          );
        })}
        {!controls.length && (
          <div className="endpoint-control">
            <span className="read-only">Только просмотр</span>
          </div>
        )}
      </div>
      <div className="card-footer">
        Узел <span>{(device.bridge_id ?? device.id).padStart(3, "0")}</span>
        {device.bridge_endpoint_id != null && <> · канал <span>{device.bridge_endpoint_id}</span></>}
      </div>
    </article>
  );
}

function DeviceEditor({
  device,
  rooms,
  onClose,
  onToast,
}: {
  device: Device;
  rooms: string[];
  onClose: () => void;
  onToast: (s: string) => void;
}) {
  const [name, setName] = useState(device.name);
  const [room, setRoom] = useState(device.room);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api(`/devices/${device.id}`, "PATCH", { name, room });
      onToast("Настройки устройства сохранены");
      onClose();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title="Настройки устройства"
      onClose={onClose}
    >
      <div className="device-summary">
        <div className="device-icon">
          <DeviceIcon kind={device.endpoints[0]?.kind || "other"} />
        </div>
        <div>
          <strong>{device.product}</strong>
          <p>
            {device.vendor} · Узел {device.bridge_id ?? device.id}
            {device.bridge_endpoint_id != null && <> · канал {device.bridge_endpoint_id}</>}
          </p>
        </div>
        <Badge tone={device.available ? "success" : "warning"} dot>
          {device.available ? "В сети" : "Не в сети"}
        </Badge>
      </div>
      <form onSubmit={save}>
        <label>
          Название
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={80}
            required
          />
        </label>
        <label>
          Комната
          <input
            list="edit-rooms"
            value={room}
            onChange={(e) => setRoom(e.target.value)}
            maxLength={60}
            required
          />
        </label>
        <datalist id="edit-rooms">
          {rooms.map((r) => (
            <option key={r} value={r} />
          ))}
        </datalist>
        <div className="endpoint-list">
          {device.endpoints.map((ep) => (
            <div key={ep.id}>
              <span>{ep.name}</span>
              <span>
                {kindLabels[ep.kind]} · канал {ep.id}
              </span>
            </div>
          ))}
        </div>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="modal-actions">
          <button type="button" className="button secondary" onClick={onClose}>
            Отмена
          </button>
          <button
            className="button primary"
            disabled={busy || !name.trim() || !room.trim()}
          >
            {busy ? (
              <LoaderCircle size={17} className="spin" />
            ) : (
              <Check size={17} />
            )}{" "}
            Сохранить
          </button>
        </div>
      </form>
    </Modal>
  );
}

function ConnectionRemoval({ target, bridge = false, connected, onClose, onRemoved }: {
  target: Pick<Device, "id" | "name">;
  bridge?: boolean;
  connected: boolean;
  onClose: () => void;
  onRemoved: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function remove(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !connected) return;
    setBusy(true);
    setError("");
    try {
      await api(`/${bridge ? "bridges" : "devices"}/${target.id}`, "DELETE");
      onRemoved();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  return <Modal title={bridge ? "Отключить мост" : "Удалить устройство"} onClose={() => { if (!busy) onClose(); }}>
    <form onSubmit={remove}>
      <p>{bridge
        ? `Отключить «${target.name}»? Все устройства этого моста будут удалены из MatterPod. Подключения к другим экосистемам сохранятся.`
        : `Удалить «${target.name}» из MatterPod? Подключения к другим экосистемам сохранятся.`}</p>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="modal-actions">
        <button type="button" className="button secondary" onClick={onClose} disabled={busy}>Отмена</button>
        <button type="submit" className="button danger" disabled={busy || !connected}>{bridge ? "Да, отключить" : "Да, удалить"}</button>
      </div>
    </form>
  </Modal>;
}

function BridgeConnections({ bridges, devices, connected, onRemove }: {
  bridges: Bridge[];
  devices: Device[];
  connected: boolean;
  onRemove: (id: string) => void;
}) {
  return <section className="bridge-section" aria-label="Мосты Matter">
    <h2>Мосты Matter</h2>
    <ul className="history-list">
      {bridges.map(bridge => <li className="bridge-row" key={bridge.id}>
        <div className="history-summary">
          <strong>{bridge.name}</strong>
          <p>Узел {bridge.id.padStart(3, "0")} · Устройств — {devices.filter(device => device.bridge_id === bridge.id).length}</p>
        </div>
        <Badge tone={bridge.available ? "success" : "warning"} dot>{bridge.available ? "В сети" : "Не в сети"}</Badge>
        <button className="button secondary danger-text" disabled={!connected} onClick={() => onRemove(bridge.id)}>
          Отключить
        </button>
      </li>)}
    </ul>
  </section>;
}

const demoMatterCode = "3497-011-2332";

function CommissionModal({
  state,
  operation,
  onOperation,
  onClose,
  onDevices,
  onToast,
}: {
  state: State;
  operation?: Operation;
  onOperation: (id: string) => void;
  onClose: () => void;
  onDevices: () => void;
  onToast: (s: string) => void;
}) {
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("Новое устройство");
  const [room, setRoom] = useState("Без комнаты");
  const [retry, setRetry] = useState(false);
  const active = retry ? undefined : operation;
  const bridgeId = active?.bridge_id ?? state.bridges?.find(bridge => bridge.id === active?.device_id)?.id;
  const device = state.devices.find((d) => d.id === active?.device_id);
  useEffect(() => {
    if (device) {
      setName(device.name);
      setRoom(device.room);
    }
  }, [device?.id]);
  const step = active?.state === "succeeded" ? 3 : active ? 2 : 1;
  function pasteCode(e: React.ClipboardEvent<HTMLInputElement>) {
    const { selectionStart, selectionEnd, value } = e.currentTarget;
    if (selectionStart !== 0 || selectionEnd !== value.length) return;

    const pastedCode = e.clipboardData.getData("text/plain").trim();
    const formattedCode = pastedCode.replace(
      /^(\d{4})(\d{3})(\d{4})$/,
      "$1-$2-$3",
    );
    if (formattedCode === pastedCode) return;

    e.preventDefault();
    setCode(formattedCode);
  }
  async function connect(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const result = await api<Operation>("/commission", "POST", { code });
      setCode("");
      setRetry(false);
      onOperation(result.id);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api(`/devices/${active?.device_id}`, "PATCH", { name, room });
      onToast("Устройство готово к работе");
      onClose();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={step === 3 ? bridgeId ? "Мост подключён" : "Настройка устройства" : "Добавить устройство"}
      onClose={onClose}
    >
      <ol className="stepper" aria-label="Этапы подключения">
        {["Matter-код", "Подключение", bridgeId ? "Готово" : "Настройка"].map((label, index) => (
          <li className={step > index + 1 ? "completed" : ""} aria-current={step === index + 1 ? "step" : undefined} key={label}>
            <span aria-hidden="true">{step > index + 1 ? <Check size={13} /> : index + 1}</span>
            {label}
          </li>
        ))}
      </ol>
      {step === 1 && (
        <form onSubmit={connect}>
          <div className="instruction">
            <Radio size={23} />
            <div>
              <strong>Устройство уже должно быть в сети</strong>
              <p>
                В приложении, где оно подключено, откройте совместный доступ
                Matter и получите новый код подключения.
              </p>
            </div>
          </div>
          {state.status.mode === "demo" && (
            <p className="demo-hint">
              Код для деморежима{" "}
              <button type="button" onClick={() => setCode(demoMatterCode)}>
                {demoMatterCode}
              </button>
            </p>
          )}
          <label>
            Matter-код
            <input
              className="code-input"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              onPaste={pasteCode}
              placeholder="0000-000-0000"
              maxLength={128}
              aria-describedby="matter-code-format"
              autoComplete="off"
              spellCheck={false}
              required
            />
          </label>
          <p className="field-hint" id="matter-code-format">
            11 или 21 цифра либо строка QR-кода, начинающаяся с MT:
          </p>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <div className="privacy-note">
            <LockKeyhole size={15} /> Код используется только для подключения
          </div>
          <div className="modal-actions">
            <button
              type="button"
              className="button secondary"
              onClick={onClose}
            >
              Отмена
            </button>
            <button
              className="button primary"
              disabled={busy || !code.trim() || !state.status.connected}
            >
              {busy ? (
                <LoaderCircle size={17} className="spin" />
              ) : (
                <Plus size={17} />
              )}{" "}
              Подключить
            </button>
          </div>
        </form>
      )}
      {step === 2 && (
        <div className="commission-progress">
          <div
            className={`progress-orb ${active?.state === "pending" ? "" : "failed"}`}
          >
            {active?.state === "pending" ? (
              <Radio size={34} />
            ) : (
              <CircleHelp size={34} />
            )}
          </div>
          <h3>
            {active?.state === "pending"
              ? "Устанавливаем связь"
              : "Подключение не подтверждено"}
          </h3>
          <p>{active?.message}</p>
          {active?.state === "pending" ? (
            <>
              <div className="indeterminate" />
              <p className="field-hint">
                Это может занять несколько минут. Окно можно закрыть —
                подключение продолжится.
              </p>
            </>
          ) : (
            <div className="inline-actions">
              <button className="button secondary" onClick={onClose}>
                К устройствам
              </button>
              <button
                className="button primary"
                onClick={() => {
                  setRetry(true);
                  setError("");
                }}
              >
                Ввести код снова
              </button>
            </div>
          )}
        </div>
      )}
      {step === 3 && bridgeId && (
        <>
          <div className="success-line">
            <span><CheckCheck size={26} /></span>
            <div>
              <strong>{state.bridges?.find(bridge => bridge.id === bridgeId)?.name ?? "Мост Matter"}</strong>
              <p>Устройств — {state.devices.filter(device => device.bridge_id === bridgeId).length}</p>
            </div>
          </div>
          <p className="field-hint">Задайте название и комнату каждого устройства в разделе «Устройства».</p>
          <div className="modal-actions">
            <button className="button primary" onClick={onDevices}>К устройствам</button>
          </div>
        </>
      )}
      {step === 3 && !bridgeId && (
        <form onSubmit={save}>
          <div className="success-line">
            <span>
              <CheckCheck size={26} />
            </span>
            <div>
              <strong>Соединение установлено</strong>
            </div>
          </div>
          <label>
            Название
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              maxLength={80}
              required
            />
          </label>
          <label>
            Комната
            <input
              list="new-rooms"
              value={room}
              onChange={(e) => setRoom(e.target.value)}
              maxLength={60}
              required
            />
          </label>
          <datalist id="new-rooms">
            {[...new Set(state.devices.map((d) => d.room))].map((r) => (
              <option key={r} value={r} />
            ))}
          </datalist>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <div className="modal-actions">
            <button
              className="button primary"
              disabled={busy || !name.trim() || !room.trim()}
            >
              {busy ? (
                <LoaderCircle size={17} className="spin" />
              ) : (
                <Check size={17} />
              )}{" "}
              Готово
            </button>
          </div>
        </form>
      )}
    </Modal>
  );
}

function App() {
  const [state, setState] = useState<State | null>(null);
  const [online, setOnline] = useState(false);
  const [view, setView] = useState<View>(locationView);
  const satelliteRegistry = useSatelliteRegistry(view === "voice" || view === "satellites");
  const [query, setQuery] = useState("");
  const [room, setRoom] = useState("Все комнаты");
  const [filter, setFilter] = useState("all");
  const [adding, setAdding] = useState(false);
  const [operationId, setOperationId] = useState(
    () => sessionStorage.getItem("matterpod-operation") || "",
  );
  const [deviceDialog, setDeviceDialog] = useState<{ id: string; action: CardAction } | null>(null);
  const [bridgeDialogId, setBridgeDialogId] = useState<string | null>(null);
  const [system, setSystem] = useState(false);
  const [menu, setMenu] = useState(false);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(() => {
    try { return localStorage.getItem("matterpod-sidebar-collapsed") === "true"; }
    catch { return false; }
  });
  const menuButton = useRef<HTMLButtonElement>(null);
  const navigation = useRef<HTMLElement>(null);
  const deviceSearch = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [toast, setToast] = useState("");
  const [toastError, setToastError] = useState(false);

  useEffect(() => {
    const syncLocation = () => {
      const next = locationView();
      const { pathname, search, hash } = window.location;
      if (pathname === "/" || pathname === "/rooms" || pathname === "/rooms/") {
        window.history.replaceState(window.history.state, "", `/${next}${search}${hash}`);
      }
      setView(next);
      setMenu(false);
      setAdding(false);
      setDeviceDialog(null);
      setBridgeDialogId(null);
      setSystem(false);
    };
    syncLocation();
    window.addEventListener("popstate", syncLocation);
    return () => window.removeEventListener("popstate", syncLocation);
  }, []);

  useEffect(() => {
    if (!menu) return;
    const desktop = matchMedia("(min-width: 761px)");
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const close = () => setMenu(false);
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    const onResize = () => {
      if (desktop.matches) close();
    };
    navigation.current?.querySelector<HTMLElement>('[aria-current="page"]')?.focus();
    window.addEventListener("keydown", onKey);
    desktop.addEventListener("change", onResize);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", onKey);
      desktop.removeEventListener("change", onResize);
      if (!desktop.matches) menuButton.current?.focus();
    };
  }, [menu]);

  useEffect(() => {
    const source = new EventSource("/api/events");
    source.addEventListener("state", (event) => {
      setState(JSON.parse((event as MessageEvent).data));
      setOnline(true);
    });
    source.onerror = () => setOnline(false);
    return () => source.close();
  }, []);
  useEffect(() => {
    if (!toast) return;
    const id = setTimeout(() => setToast(""), 6000);
    return () => clearTimeout(id);
  }, [toast]);

  const devices = state?.devices || [];
  const bridges = state?.bridges || [];
  const navCounts: Partial<Record<View, number>> = {
    devices: state?.devices.length,
    satellites: satelliteRegistry.data?.satellites.length,
  };
  const rooms = [...new Set(devices.map((d) => d.room))].sort();
  const available = devices.filter((d) => d.available).length;
  const active = devices.filter(
    (d) => d.available && d.endpoints.some((ep) => ep.power),
  ).length;
  const connected = online && !!state?.status.connected;
  const demo = state?.status.mode === "demo";
  const connectionStatus = connected ? "На связи" : !state ? "Соединение…" : online
    ? "Контроллер недоступен" : "Связь потеряна";
  const connectionTone = connected ? "success" : state ? "warning" : "neutral";
  const pending = state?.operations.find((o) => o.state === "pending");
  const operation =
    state?.operations.find((o) => o.id === operationId) || pending;
  const dialogDevice = devices.find((device) => device.id === deviceDialog?.id);
  const dialogBridge = bridges.find(bridge => bridge.id === bridgeDialogId);
  const filtered = devices.filter(
    (d) =>
      (room === "Все комнаты" || d.room === room) &&
      (filter === "all" ||
        (filter === "online" ? d.available : !d.available)) &&
      `${d.name} ${d.vendor} ${d.room}`
        .toLowerCase()
        .includes(query.toLowerCase()),
  );

  function notify(text: string, error = false) {
    setToastError(error);
    setToast(text);
  }
  function beginAdd() {
    const id = pending?.id || "";
    setOperationId(id);
    if (id) sessionStorage.setItem("matterpod-operation", id);
    else sessionStorage.removeItem("matterpod-operation");
    setAdding(true);
  }
  function navigate(next: View) {
    if (next !== locationView()) {
      window.history.pushState(null, "", "/" + next);
    }
    setView(next);
    setMenu(false);
  }
  function followViewLink(event: React.MouseEvent<HTMLAnchorElement>, next: View) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
    navigate(next);
  }
  function toggleSidebar() {
    const next = !sidebarCollapsed;
    setSidebarCollapsed(next);
    try { localStorage.setItem("matterpod-sidebar-collapsed", String(next)); } catch {}
  }
  async function controlChannel(device: Device, ep: Endpoint, command: ChannelCommand) {
    const key = `${device.id}/${ep.id}`;
    setBusy((v) => ({ ...v, [key]: true }));
    try {
      const path = "on" in command ? "power" : "light";
      await api(`/devices/${device.id}/endpoints/${ep.id}/${path}`, "POST", command);
    } catch (e) {
      notify(message(e), true);
    } finally {
      setBusy((v) => ({ ...v, [key]: false }));
    }
  }

  return (
    <div className="app-shell" data-sidebar-collapsed={sidebarCollapsed}>
      {menu && (
        <button
          className="nav-backdrop"
          aria-label="Закрыть меню"
          tabIndex={-1}
          onClick={() => setMenu(false)}
        />
      )}
      <aside className={`sidebar ${menu ? "open" : ""}`}>
        <div className="sidebar-header">
          <a className="brand" href="/" aria-label="MatterPod — главная">
            <span className="brand-symbol" aria-hidden="true"><AudioLines size={22} /></span>
            <span className="brand-wordmark">matter<span>pod</span></span>
          </a>
          <button className="icon-button menu-close" aria-label="Закрыть навигацию" onClick={() => setMenu(false)}>
            <X size={20} aria-hidden="true" />
          </button>
        </div>
        <nav id="main-navigation" ref={navigation} className="main-nav" aria-label="Основная навигация">
          {(Object.keys(tabs) as View[]).map((tab) => {
            const Icon = tabs[tab];
            const count = navCounts[tab];
            return (
              <a key={tab} href={`/${tab}`} aria-current={view === tab ? "page" : undefined}
                aria-label={viewLabels[tab]} title={sidebarCollapsed ? viewLabels[tab] : undefined}
                onClick={event => followViewLink(event, tab)}>
                <Icon size={18} aria-hidden="true" /><span className="nav-label">{viewLabels[tab]}</span>
                {count !== undefined && <span className="nav-count" aria-hidden="true">{count}</span>}
                {tab === "history" && pending && <span className="pending-dot" aria-hidden="true" />}
              </a>
            );
          })}
        </nav>
        <div className="sidebar-bottom">
          <button
            className="system-nav"
            aria-label="Система"
            title={sidebarCollapsed ? "Система" : undefined}
            onClick={() => {
              setSystem(true);
              setMenu(false);
            }}
          >
            <Settings2 size={18} aria-hidden="true" />
            <span className="nav-label">Система</span>
          </button>
          <button className="sidebar-toggle" onClick={toggleSidebar} aria-controls="main-navigation"
            aria-expanded={!sidebarCollapsed} aria-label={sidebarCollapsed ? "Развернуть панель" : "Свернуть панель"}
            title={sidebarCollapsed ? "Развернуть панель" : "Свернуть панель"}>
            {sidebarCollapsed ? <PanelLeftOpen size={18} aria-hidden="true" /> : <PanelLeftClose size={18} aria-hidden="true" />}
            <span className="nav-label">Свернуть</span>
          </button>
        </div>
      </aside>
      <div className="main-shell" inert={menu}>
        <header className="topbar">
          <div className="topbar-inner">
            <div className="page-title">
              <button
                className="icon-button menu-button"
                aria-label="Открыть меню"
                aria-controls="main-navigation"
                aria-expanded={menu}
                ref={menuButton}
                onClick={() => setMenu(true)}
              >
                <Menu size={21} aria-hidden="true" />
              </button>
              <h1>{view === "history" ? "Журнал подключений" : viewLabels[view]}</h1>
            </div>
            <div className="topbar-connection">
              <div className="topbar-status" role="status">
                {connected
                  ? <span className="status-dot" role="img" aria-label={connectionStatus} />
                  : <Badge tone={connectionTone} dot>{connectionStatus}</Badge>}
              </div>
              {demo && <span className="demo-banner">Виртуальные устройства</span>}
            </div>
            <ThemeControl />
          </div>
        </header>
        <main>
          {!online && state && (
            <div className="connection-warning" role="status">
              <WifiOff size={17} /> Связь с панелью потеряна. Показываем
              последние данные, переподключаемся…
            </div>
          )}
          {online && !state?.status.connected && (
            <div className="connection-warning" role="status">
              <WifiOff size={17} /> Matter-контроллер недоступен. Проверьте его
              запуск и сеть Debian.
            </div>
          )}
          {view === "voice" && <VoiceView
            satellites={satelliteRegistry.data?.satellites}
            satelliteError={satelliteRegistry.connectionError}
            onSatellitesClick={event => followViewLink(event, "satellites")}
          />}
          {view === "satellites" && <SatellitesView {...satelliteRegistry} />}
          {view === "devices" && (
            <>
              {state && <section className="stats" aria-label="Состояние устройств">
                <div className="stat">
                  <div className="stat-icon"><Layers3 size={18} aria-hidden="true" /></div>
                  <div>
                    <span>Всего устройств</span>
                    <strong>{devices.length}</strong>
                  </div>
                </div>
                <div className="stat">
                  <div className="stat-icon"><Wifi size={18} aria-hidden="true" /></div>
                  <div>
                    <span>В сети</span>
                    <strong>{available}</strong>
                  </div>
                </div>
                <div className="stat">
                  <div className="stat-icon"><Lightbulb size={18} aria-hidden="true" /></div>
                  <div>
                    <span>Включены</span>
                    <strong>{active}</strong>
                  </div>
                </div>
              </section>}
              <section className="devices-section">
                <div className="device-toolbar">
                  <div className="device-toolbar-actions">
                    <div
                      className="filter-tabs"
                      role="group"
                      aria-label="Доступность"
                    >
                      <button
                        aria-pressed={filter === "all"}
                        onClick={() => setFilter("all")}
                      >
                        Все устройства
                      </button>
                      <button
                        aria-pressed={filter === "online"}
                        onClick={() => setFilter("online")}
                      >
                        В сети
                      </button>
                      <button
                        aria-pressed={filter === "offline"}
                        onClick={() => setFilter("offline")}
                      >
                        Не в сети
                      </button>
                    </div>
                    <button className="button primary" onClick={beginAdd} disabled={!connected}>
                      <Plus size={17} aria-hidden="true" /> Добавить устройство
                    </button>
                  </div>
                  <div className="search-controls">
                    <label className="select-wrap">
                      <MapPin size={15} aria-hidden="true" />
                      <select
                        aria-label="Фильтр по комнате"
                        value={room}
                        onChange={(e) => setRoom(e.target.value)}
                      >
                        <option>Все комнаты</option>
                        {rooms.map((r) => (
                          <option key={r}>{r}</option>
                        ))}
                      </select>
                      <ChevronDown size={13} aria-hidden="true" />
                    </label>
                    <label className="search">
                      <Search size={16} />
                      <input
                        ref={deviceSearch}
                        aria-label="Поиск устройств"
                        placeholder="Найти устройство"
                        value={query}
                        onChange={(e) => setQuery(e.target.value)}
                      />
                    </label>
                  </div>
                </div>
                {!state ? (
                  <div className="empty-state">
                    <LoaderCircle size={30} className="spin" />
                    <h3>Подключаемся к MatterPod</h3>
                    <p>Ожидаем данные локального сервера.</p>
                  </div>
                ) : !filtered.length ? (
                  <div className="empty-state">
                    <Layers3 size={35} />
                    <h3>
                      {devices.length
                        ? "Устройства не найдены"
                        : "Нет подключённых устройств"}
                    </h3>
                    <p>
                      {devices.length
                        ? "Попробуйте изменить поиск или фильтры."
                        : "Для подключения нужен Matter-код устройства."}
                    </p>
                    {devices.length > 0 && (
                      <button
                        className="button secondary"
                        onClick={() => {
                          setRoom("Все комнаты");
                          setFilter("all");
                          setQuery("");
                        }}
                      >
                        Сбросить фильтры
                      </button>
                    )}
                  </div>
                ) : (
                  <div className="device-grid">
                    {filtered.map((device) => (
                      <DeviceCard
                        key={device.id}
                        device={device}
                        canControl={connected}
                        busy={busy}
                        onControl={controlChannel}
                        onAction={action => setDeviceDialog({ id: device.id, action })}
                      />
                    ))}
                  </div>
                )}
              </section>
            </>
          )}
          {view === "history" && (
            <>
              {bridges.length > 0 && <BridgeConnections bridges={bridges} devices={devices}
                connected={connected} onRemove={setBridgeDialogId} />}
              <section className="history-section" aria-label="Попытки подключения">
                <p className="section-hint">Последние 30 попыток подключения</p>
                {!state ? (
                  <div className="empty-state" role="status">
                    <LoaderCircle size={24} className="spin" aria-hidden="true" />
                    <p>Загружаем подключения…</p>
                  </div>
                ) : state.operations.length ? (
                  <ul className="history-list">
                    {state.operations.map(operation => {
                      const status = operationStatuses[operation.state];
                      const name = devices.find(device => device.id === operation.device_id)?.name
                        ?? bridges.find(bridge => bridge.id === (operation.bridge_id ?? operation.device_id))?.name;
                      return <li className="history-row" key={operation.id}>
                        <div className="history-summary">
                          {name && <strong>{name}</strong>}
                          <p>{operation.message}</p>
                        </div>
                        <Badge tone={status.tone} dot>{status.label}</Badge>
                        <time dateTime={operation.created_at}>{time(operation.created_at)}</time>
                        {operation.state === "pending" && (
                          <button className="button secondary" onClick={() => {
                            setOperationId(operation.id);
                            setAdding(true);
                          }}>Открыть</button>
                        )}
                      </li>;
                    })}
                  </ul>
                ) : (
                  <div className="empty-state">
                    <Activity size={26} aria-hidden="true" />
                    <h3>Подключений пока нет</h3>
                  </div>
                )}
              </section>
            </>
          )}
        </main>
      </div>
      {((pending && !adding) || toast) && <div className="feedback-stack" inert={menu}>
        {pending && !adding && (
          <button
            className="pending-float"
            onClick={() => {
              setOperationId(pending.id);
              setAdding(true);
            }}
          >
            <LoaderCircle className="spin" size={18} aria-hidden="true" /> Подключаем устройство
          </button>
        )}
        {toast && (
          <div
            className={`toast ${toastError ? "toast-error" : ""}`}
            role={toastError ? "alert" : "status"}
          >
            {toastError ? <CircleHelp size={19} aria-hidden="true" /> : <Check size={19} aria-hidden="true" />}
            <span>{toast}</span>
            <button className="icon-button" aria-label="Закрыть уведомление" onClick={() => setToast("")}>
              <X size={16} aria-hidden="true" />
            </button>
          </div>
        )}
      </div>}
      {adding && state && (
        <CommissionModal
          state={state}
          operation={operation}
          onOperation={(id) => {
            setOperationId(id);
            sessionStorage.setItem("matterpod-operation", id);
          }}
          onClose={() => setAdding(false)}
          onDevices={() => {
            setAdding(false);
            navigate("devices");
          }}
          onToast={notify}
        />
      )}
      {dialogDevice && deviceDialog?.action === "edit" && (
        <DeviceEditor
          key={dialogDevice.id}
          device={dialogDevice}
          rooms={rooms}
          onClose={() => setDeviceDialog(null)}
          onToast={notify}
        />
      )}
      {dialogDevice && deviceDialog?.action === "delete" && (
        <ConnectionRemoval
          key={dialogDevice.id}
          target={dialogDevice}
          connected={connected}
          onClose={() => setDeviceDialog(null)}
          onRemoved={() => {
            setDeviceDialog(current => current === deviceDialog ? null : current);
            notify("Устройство удалено из MatterPod");
            requestAnimationFrame(() => deviceSearch.current?.focus());
          }}
        />
      )}
      {dialogBridge && (
        <ConnectionRemoval
          key={dialogBridge.id}
          target={dialogBridge}
          bridge
          connected={connected}
          onClose={() => setBridgeDialogId(null)}
          onRemoved={() => {
            setBridgeDialogId(null);
            notify("Мост отключён");
          }}
        />
      )}
      {system && (
        <Modal
          title="Система MatterPod"
          onClose={() => setSystem(false)}
        >
          <dl className="system-details">
            <div>
              <dt>Режим работы</dt>
              <dd>{state ? <Badge tone={demo ? "accent" : "neutral"}>{demo ? "Демонстрационный" : "Реальные устройства"}</Badge> : "Ожидание данных"}</dd>
            </div>
            <div>
              <dt>Веб-панель</dt>
              <dd><Badge tone={online ? "success" : state ? "warning" : "neutral"} dot>
                {online ? "На связи" : state ? "Нет соединения" : "Соединение…"}
              </Badge></dd>
            </div>
            <div>
              <dt>Matter-контроллер</dt>
              <dd><Badge tone={connectionTone} dot>{connected ? "Подключён" : connectionStatus}</Badge></dd>
            </div>
            <div>
              <dt>Подключённые устройства</dt>
              <dd>{state ? devices.length : "—"}</dd>
            </div>
            <div>
              <dt>Доступ</dt>
              <dd>Локальная сеть, без пароля</dd>
            </div>
          </dl>
          {state && <div className="instruction">
            <ShieldCheck size={22} />
            <p>
              {demo
                ? "Устройства в этом режиме виртуальные. Все изменения сохраняются отдельно от реальной Matter-сети."
                : "Для подключения откройте совместный доступ Matter в текущей экосистеме. Для Thread нужен существующий Border Router."}
            </p>
          </div>}
          <div className="modal-actions">
            <button
              className="button secondary"
              onClick={() => setSystem(false)}
            >
              Понятно
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
