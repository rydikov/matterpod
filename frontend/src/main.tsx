import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  AudioLines,
  Box,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  CircleHelp,
  CircuitBoard,
  Command,
  Cpu,
  Ellipsis,
  Fingerprint,
  House,
  Layers3,
  Lightbulb,
  LoaderCircle,
  LockKeyhole,
  Menu,
  Plug,
  Plus,
  Radio,
  Search,
  Settings2,
  ShieldCheck,
  Sparkles,
  Thermometer,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import "@fontsource/manrope/latin-400.css";
import "@fontsource/manrope/latin-500.css";
import "@fontsource/manrope/latin-600.css";
import "@fontsource/manrope/latin-700.css";
import "@fontsource/manrope/latin-800.css";
import "@fontsource/manrope/cyrillic-400.css";
import "@fontsource/manrope/cyrillic-500.css";
import "@fontsource/manrope/cyrillic-600.css";
import "@fontsource/manrope/cyrillic-700.css";
import "@fontsource/manrope/cyrillic-800.css";
import "@fontsource/space-grotesk/latin-400.css";
import "@fontsource/space-grotesk/latin-500.css";
import "@fontsource/space-grotesk/latin-600.css";
import {
  api,
  type Device,
  type Endpoint,
  type Operation,
  type State,
} from "./api";
import "./styles.css";

type View = "devices" | "rooms" | "history";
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

function Modal({
  title,
  eyebrow,
  onClose,
  children,
  wide = false,
}: {
  title: string;
  eyebrow: string;
  onClose: () => void;
  children: React.ReactNode;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    ref.current?.showModal();
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className={`modal ${wide ? "wide" : ""}`}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-inner">
        <header className="modal-header">
          <div>
            <span className="eyebrow">{eyebrow}</span>
            <h2>{title}</h2>
          </div>
          <button
            className="icon-button"
            onClick={onClose}
            aria-label="Закрыть"
          >
            <X size={21} />
          </button>
        </header>
        {children}
      </div>
    </dialog>
  );
}

function Speaker() {
  return (
    <div className="speaker-scene" aria-hidden="true">
      <div className="scene-grid" />
      <div className="orbit orbit-one" />
      <div className="orbit orbit-two" />
      <div className="satellite satellite-light">
        <Lightbulb size={20} />
      </div>
      <div className="satellite satellite-plug">
        <Plug size={19} />
      </div>
      <div className="speaker-glow" />
      <div className="speaker">
        <div className="speaker-top">
          <span />
          <span />
          <span />
          <span />
        </div>
        <div className="speaker-fabric" />
        <div className="speaker-mark">
          <AudioLines size={29} />
        </div>
        <div className="speaker-rim" />
      </div>
      <div className="scene-caption">
        <span /> MATTERPOD CORE
      </div>
    </div>
  );
}

function DeviceCard({
  device,
  canControl,
  busy,
  onPower,
  onEdit,
}: {
  device: Device;
  canControl: boolean;
  busy: Record<string, boolean>;
  onPower: (d: Device, ep: Endpoint) => void;
  onEdit: () => void;
}) {
  const primary =
    device.endpoints.find((ep) => ep.on_off) || device.endpoints[0];
  const kind = primary?.kind || "other";
  const powered = device.available && device.endpoints.some((ep) => ep.power);
  return (
    <article
      className={`device-card ${powered ? "powered" : ""} ${!device.available ? "unavailable" : ""}`}
    >
      <div className="card-top">
        <div className={`device-icon ${kind}`}>
          <DeviceIcon kind={kind} />
        </div>
        <span className="room-tag">{device.room}</span>
        <button
          className="icon-button more"
          aria-label={`Настроить ${device.name}`}
          onClick={onEdit}
        >
          <Ellipsis size={20} />
        </button>
      </div>
      <button className="device-title" onClick={onEdit}>
        <h3>{device.name}</h3>
        <span>
          {kindLabels[kind]}
          <span className="separator">/</span>
          {device.vendor}
        </span>
      </button>
      <div className="card-controls">
        {device.endpoints
          .filter((ep) => ep.on_off)
          .map((ep) => (
            <div className="endpoint-control" key={ep.id}>
              <span
                className={`power-label ${ep.power && device.available ? "on" : ""}`}
              >
                <span className="status-dot" />
                {device.endpoints.filter((e) => e.on_off).length > 1
                  ? ep.name
                  : !device.available
                    ? "Не в сети"
                    : ep.power === null
                      ? "Неизвестно"
                      : ep.power
                        ? "Включено"
                        : "Выключено"}
              </span>
              <button
                type="button"
                role="switch"
                aria-checked={ep.power === true}
                aria-label={`${device.name}: ${ep.name}`}
                className={`toggle ${ep.power ? "active" : ""}`}
                disabled={
                  !canControl ||
                  !device.available ||
                  busy[`${device.id}/${ep.id}`]
                }
                onClick={() => onPower(device, ep)}
              >
                <span>
                  {busy[`${device.id}/${ep.id}`] ? (
                    <LoaderCircle size={13} className="spin" />
                  ) : null}
                </span>
              </button>
            </div>
          ))}
        {!device.endpoints.some((ep) => ep.on_off) && (
          <div className="endpoint-control">
            <span className="power-label">
              <span className="status-dot" />
              {device.available ? "В сети" : "Не в сети"}
            </span>
            <span className="read-only">Только просмотр</span>
          </div>
        )}
      </div>
      <div className="card-footer">
        <span>
          <CircuitBoard size={13} /> MATTER
        </span>
        <span>NODE {device.id.padStart(3, "0")}</span>
      </div>
    </article>
  );
}

function DeviceEditor({
  device,
  rooms,
  connected,
  onClose,
  onToast,
}: {
  device: Device;
  rooms: string[];
  connected: boolean;
  onClose: () => void;
  onToast: (s: string) => void;
}) {
  const [name, setName] = useState(device.name);
  const [room, setRoom] = useState(device.room);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [confirm, setConfirm] = useState(false);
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
  async function remove() {
    setBusy(true);
    setError("");
    try {
      await api(`/devices/${device.id}`, "DELETE");
      onToast("Устройство удалено из MatterPod");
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
      eyebrow="ВАШЕ ПРОСТРАНСТВО"
      onClose={onClose}
    >
      <div className="device-summary">
        <div className="device-icon">
          <DeviceIcon kind={device.endpoints[0]?.kind || "other"} />
        </div>
        <div>
          <strong>{device.product}</strong>
          <p>
            {device.vendor} · Node {device.id}
          </p>
        </div>
        <span className={`chip ${device.available ? "green" : ""}`}>
          {device.available ? "В сети" : "Не в сети"}
        </span>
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
      <div className="danger-zone">
        {confirm ? (
          <>
            <p>
              Удалить устройство из MatterPod? Подключения к другим экосистемам
              сохранятся.
            </p>
            <div className="inline-actions">
              <button
                className="button danger"
                disabled={busy || !connected}
                onClick={remove}
              >
                Да, удалить
              </button>
              <button
                className="button secondary"
                disabled={busy}
                onClick={() => setConfirm(false)}
              >
                Оставить
              </button>
            </div>
          </>
        ) : (
          <button
            className="text-button danger-text"
            disabled={busy || !connected}
            onClick={() => setConfirm(true)}
          >
            Удалить устройство
          </button>
        )}
      </div>
    </Modal>
  );
}

function CommissionModal({
  state,
  operation,
  onOperation,
  onClose,
  onToast,
}: {
  state: State;
  operation?: Operation;
  onOperation: (id: string) => void;
  onClose: () => void;
  onToast: (s: string) => void;
}) {
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("Новое устройство");
  const [room, setRoom] = useState("Без комнаты");
  const [retry, setRetry] = useState(false);
  const active = retry ? undefined : operation;
  const device = state.devices.find((d) => d.id === active?.device_id);
  useEffect(() => {
    if (device) {
      setName(device.name);
      setRoom(device.room);
    }
  }, [device?.id]);
  const step = active?.state === "succeeded" ? 3 : active ? 2 : 1;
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
      title={step === 3 ? "Добро пожаловать домой" : "Добавить устройство"}
      eyebrow="НОВОЕ ПОДКЛЮЧЕНИЕ"
      onClose={onClose}
    >
      <div className="stepper">
        {["Matter-код", "Подключение", "Готово"].map((s, i) => (
          <div className={step >= i + 1 ? "selected" : ""} key={s}>
            <span>{step > i + 1 ? <Check size={13} /> : i + 1}</span>
            {s}
          </div>
        ))}
      </div>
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
              Деморежим: используйте код{" "}
              <button type="button" onClick={() => setCode("34970112332")}>
                3497-011-2332
              </button>
              . Реальное устройство не подключается.
            </p>
          )}
          <label>
            Matter-код
            <input
              className="code-input"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="0000-000-0000"
              maxLength={128}
              autoComplete="off"
              spellCheck={false}
              required
            />
          </label>
          <p className="field-hint">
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
      {step === 3 && (
        <form onSubmit={save}>
          <div className="success-line">
            <span>
              <CheckCheck size={26} />
            </span>
            <div>
              <strong>Соединение установлено</strong>
              <p>Осталось добавить немного индивидуальности.</p>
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
  const [view, setView] = useState<View>("devices");
  const [query, setQuery] = useState("");
  const [room, setRoom] = useState("Все комнаты");
  const [filter, setFilter] = useState("all");
  const [adding, setAdding] = useState(false);
  const [operationId, setOperationId] = useState(
    () => sessionStorage.getItem("matterpod-operation") || "",
  );
  const [editId, setEditId] = useState<string | null>(null);
  const [system, setSystem] = useState(false);
  const [menu, setMenu] = useState(false);
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [toast, setToast] = useState("");
  const [toastError, setToastError] = useState(false);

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
  const rooms = [...new Set(devices.map((d) => d.room))].sort();
  const available = devices.filter((d) => d.available).length;
  const active = devices.filter(
    (d) => d.available && d.endpoints.some((ep) => ep.power),
  ).length;
  const connected = online && !!state?.status.connected;
  const demo = state?.status.mode === "demo";
  const pending = state?.operations.find((o) => o.state === "pending");
  const operation =
    state?.operations.find((o) => o.id === operationId) || pending;
  const editing = devices.find((d) => d.id === editId);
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
    setView(next);
    setMenu(false);
  }
  async function power(device: Device, ep: Endpoint) {
    const key = `${device.id}/${ep.id}`;
    setBusy((v) => ({ ...v, [key]: true }));
    try {
      await api(`/devices/${device.id}/endpoints/${ep.id}/power`, "POST", {
        on: !ep.power,
      });
    } catch (e) {
      notify(message(e), true);
    } finally {
      setBusy((v) => ({ ...v, [key]: false }));
    }
  }

  return (
    <div className="app-shell">
      {menu && (
        <button
          className="nav-backdrop"
          aria-label="Закрыть меню"
          onClick={() => setMenu(false)}
        />
      )}
      <aside className={`sidebar ${menu ? "open" : ""}`}>
        <a className="brand" href="/" aria-label="MatterPod — главная">
          <span className="brand-symbol">
            <AudioLines size={24} />
          </span>
          <span>
            matter<span className="brand-light">pod</span>
          </span>
        </a>
        <div className="workspace">
          <div className="workspace-icon">
            <House size={19} />
          </div>
          <div>
            <strong>Мой дом</strong>
            <span>Личное пространство</span>
          </div>
          <LockKeyhole size={13} />
        </div>
        <span className="nav-heading">ПРОСТРАНСТВО</span>
        <nav aria-label="Основная навигация">
          <button
            className={view === "devices" ? "selected" : ""}
            onClick={() => navigate("devices")}
          >
            <Layers3 size={19} />
            Устройства<span className="nav-count">{devices.length}</span>
          </button>
          <button
            className={view === "rooms" ? "selected" : ""}
            onClick={() => navigate("rooms")}
          >
            <House size={19} />
            Комнаты
          </button>
          <button
            className={view === "history" ? "selected" : ""}
            onClick={() => navigate("history")}
          >
            <Activity size={19} />
            Подключения{pending && <span className="pending-dot" />}
          </button>
        </nav>
        <div className="sidebar-bottom">
          <div className="local-card">
            <div className="local-icon">
              <ShieldCheck size={22} />
            </div>
            <strong>Ваш дом. Ваши данные.</strong>
            <p>
              Управление устройствами
              <br />
              остаётся внутри вашей сети.
            </p>
            <span>
              <span className="status-dot" /> LOCAL FIRST
            </span>
          </div>
          <button
            className="system-nav"
            onClick={() => {
              setSystem(true);
              setMenu(false);
            }}
          >
            <Settings2 size={18} />
            Система
            <ChevronRight size={15} />
          </button>
          <div className="sidebar-foot">
            <span>MATTERPOD</span>
            <span>PROTOTYPE / 0.1</span>
          </div>
        </div>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumb">
            <button
              className="icon-button menu-button"
              aria-label="Открыть меню"
              onClick={() => setMenu(true)}
            >
              <Menu size={22} />
            </button>
            <House size={15} />
            <span>Мой дом</span>
            <ChevronRight size={13} />
            <strong>
              {view === "devices"
                ? "Устройства"
                : view === "rooms"
                  ? "Комнаты"
                  : "Подключения"}
            </strong>
          </div>
          <div className="topbar-right">
            <span
              className={`connection-badge ${connected ? "connected" : ""}`}
            >
              <span className="status-dot" />
              {connected
                ? "Система на связи"
                : !online
                  ? "Соединение…"
                  : "Контроллер недоступен"}
            </span>
            <button
              className="profile-button"
              aria-label="Информация о системе"
              onClick={() => setSystem(true)}
            >
              <AudioLines size={19} />
            </button>
          </div>
        </header>
        <main>
          <section className="page-heading">
            <div>
              <div className="eyebrow">
                <span className="little-line" /> CONTROL YOUR SPACE
              </div>
              <h1>
                {view === "devices"
                  ? "Всё начинается со связи."
                  : view === "rooms"
                    ? "У каждой комнаты свой ритм."
                    : "Новые связи вашего дома."}
              </h1>
              <p>
                {view === "devices"
                  ? "Ваши устройства. Одна экосистема. Полностью под вашим контролем."
                  : view === "rooms"
                    ? "Устройства рядом — в одном пространстве."
                    : "История добавления устройств в MatterPod."}
              </p>
            </div>
            <span className="edition">
              HOME HUB <span>01</span>
            </span>
          </section>
          {demo && (
            <div className="demo-banner">
              <Sparkles size={16} />
              <span>
                <strong>Демопространство</strong>
                <span className="desktop-copy">
                  {" "}
                  — познакомьтесь с интерфейсом без реальных устройств.
                </span>
              </span>
              <span className="demo-label">DEMO MODE</span>
            </div>
          )}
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
          {view === "devices" && (
            <>
              <section className="hero">
                <div className="hero-content">
                  <div className="hero-eyebrow">
                    <span className="hero-chip">
                      <Radio size={12} /> MATTER READY
                    </span>
                    <span>ЛОКАЛЬНЫЙ ЦЕНТР УПРАВЛЕНИЯ</span>
                  </div>
                  <h2>
                    Дом на вашей
                    <br />
                    <span>волне.</span>
                  </h2>
                  <p>
                    Объедините свет, розетки и другие устройства.
                    <br className="desktop-copy" /> Простое подключение. Никаких
                    облачных границ.
                  </p>
                  <button
                    className="button primary hero-button"
                    onClick={beginAdd}
                    disabled={!connected}
                  >
                    <Plus size={18} /> Добавить устройство
                  </button>
                  <div className="hero-caption">
                    <ShieldCheck size={14} />
                    <span>Прямое соединение по Matter</span>
                  </div>
                </div>
                <Speaker />
                <span className="hero-coordinate">
                  CONNECTED LIVING / EST. 2026
                </span>
              </section>
              <section className="stats" aria-label="Состояние дома">
                <div className="stat">
                  <div className="stat-icon purple">
                    <Layers3 size={20} />
                  </div>
                  <div>
                    <span>Всего устройств</span>
                    <strong>
                      {devices.length.toString().padStart(2, "0")}
                    </strong>
                  </div>
                  <span className="stat-note">В вашем пространстве</span>
                </div>
                <div className="stat">
                  <div className="stat-icon green">
                    <Wifi size={20} />
                  </div>
                  <div>
                    <span>В сети</span>
                    <strong>
                      {available.toString().padStart(2, "0")}
                      <small>
                        {" "}
                        / {devices.length.toString().padStart(2, "0")}
                      </small>
                    </strong>
                  </div>
                  <div className="mini-bars" aria-hidden="true">
                    {Array.from({ length: 10 }, (_, i) => (
                      <i
                        key={i}
                        className={
                          devices.length &&
                          i < (available / devices.length) * 10
                            ? "lit"
                            : ""
                        }
                      />
                    ))}
                  </div>
                </div>
                <div className="stat">
                  <div className="stat-icon pink">
                    <Lightbulb size={20} />
                  </div>
                  <div>
                    <span>Сейчас включено</span>
                    <strong>{active.toString().padStart(2, "0")}</strong>
                  </div>
                  <span className="stat-note">Всё под контролем</span>
                </div>
              </section>
              <section className="devices-section">
                <div className="section-heading">
                  <div>
                    <h2>
                      Ваши устройства <span>{devices.length}</span>
                    </h2>
                    <p>Маленькие связи. Большие возможности.</p>
                  </div>
                  <button
                    className="button secondary add-compact"
                    onClick={beginAdd}
                    disabled={!connected}
                  >
                    <Plus size={17} /> Добавить
                  </button>
                </div>
                <div className="device-toolbar">
                  <div
                    className="filter-tabs"
                    role="group"
                    aria-label="Доступность"
                  >
                    <button
                      className={filter === "all" ? "selected" : ""}
                      onClick={() => setFilter("all")}
                    >
                      Все устройства
                    </button>
                    <button
                      className={filter === "online" ? "selected" : ""}
                      onClick={() => setFilter("online")}
                    >
                      В сети
                    </button>
                    <button
                      className={filter === "offline" ? "selected" : ""}
                      onClick={() => setFilter("offline")}
                    >
                      Не в сети
                    </button>
                  </div>
                  <div className="search-controls">
                    <div className="select-wrap">
                      <House size={14} />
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
                      <ChevronDown size={13} />
                    </div>
                    <label className="search">
                      <Search size={16} />
                      <input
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
                        ? "Здесь пока ничего нет"
                        : "Начните с первого устройства"}
                    </h3>
                    <p>
                      {devices.length
                        ? "Попробуйте изменить поиск или фильтры."
                        : "Подключите устройство по Matter-коду, чтобы ваш дом стал ближе."}
                    </p>
                    {devices.length ? (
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
                    ) : (
                      <button
                        className="button primary"
                        onClick={beginAdd}
                        disabled={!connected}
                      >
                        <Plus size={17} /> Добавить устройство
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
                        onPower={power}
                        onEdit={() => setEditId(device.id)}
                      />
                    ))}
                    <button
                      className="add-tile"
                      onClick={beginAdd}
                      disabled={!connected}
                    >
                      <span>
                        <Plus size={25} />
                      </span>
                      <strong>Ещё одна связь</strong>
                      <p>Добавить Matter-устройство</p>
                    </button>
                  </div>
                )}
              </section>
            </>
          )}
          {view === "rooms" && (
            <section className="rooms-section">
              <div className="section-heading">
                <div>
                  <h2>
                    Ваши комнаты <span>{rooms.length}</span>
                  </h2>
                  <p>Назначить комнату можно в настройках любого устройства.</p>
                </div>
              </div>
              {rooms.length ? (
                <div className="room-grid">
                  {rooms.map((r, i) => (
                    <button
                      className={`room-card room-${i % 3}`}
                      key={r}
                      onClick={() => {
                        setRoom(r);
                        setFilter("all");
                        setQuery("");
                        setView("devices");
                      }}
                    >
                      <div className="room-art">
                        <House size={60} strokeWidth={0.7} />
                        <span />
                      </div>
                      <h3>{r}</h3>
                      <div>
                        <span>
                          Устройств:{" "}
                          {devices.filter((d) => d.room === r).length}
                        </span>
                        <ChevronRight size={18} />
                      </div>
                    </button>
                  ))}
                </div>
              ) : (
                <div className="empty-state">
                  <House size={32} />
                  <h3>Дом начинается с устройств</h3>
                  <p>Добавьте устройство и укажите его комнату.</p>
                  <button
                    className="button primary"
                    onClick={beginAdd}
                    disabled={!connected}
                  >
                    Добавить устройство
                  </button>
                </div>
              )}
            </section>
          )}
          {view === "history" && (
            <section className="history-section">
              <div className="section-heading">
                <div>
                  <h2>Журнал подключений</h2>
                  <p>
                    Последние 30 попыток добавления. Коды подключения не
                    сохраняются.
                  </p>
                </div>
              </div>
              {state?.operations.length ? (
                <div className="history-list">
                  {state.operations.map((o) => (
                    <div className="history-row" key={o.id}>
                      <span className={`history-icon ${o.state}`}>
                        {o.state === "pending" ? (
                          <LoaderCircle className="spin" size={20} />
                        ) : o.state === "succeeded" ? (
                          <Check size={20} />
                        ) : (
                          <CircleHelp size={20} />
                        )}
                      </span>
                      <div>
                        <strong>
                          {o.state === "pending"
                            ? "Подключаем устройство"
                            : o.state === "succeeded"
                              ? "Устройство подключено"
                              : "Подключение не подтверждено"}
                        </strong>
                        <p>{o.message}</p>
                        <time>{time(o.created_at)}</time>
                      </div>
                      {o.state === "pending" && (
                        <button
                          className="button secondary"
                          onClick={() => {
                            setOperationId(o.id);
                            setAdding(true);
                          }}
                        >
                          Открыть
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="empty-state">
                  <Activity size={33} />
                  <h3>Всё только начинается</h3>
                  <p>Здесь появятся подключения ваших устройств.</p>
                </div>
              )}
            </section>
          )}
          <footer className="page-footer">
            <span>
              <Fingerprint size={15} /> Спроектировано для вашего личного
              пространства.
            </span>
            <span>
              POWERED BY <strong>matter</strong>
              <CircuitBoard size={16} />
            </span>
          </footer>
        </main>
      </div>
      {pending && !adding && (
        <button
          className="pending-float"
          onClick={() => {
            setOperationId(pending.id);
            setAdding(true);
          }}
        >
          <LoaderCircle className="spin" size={18} /> Подключаем устройство
          <ChevronRight size={16} />
        </button>
      )}
      {toast && (
        <div
          className={`toast ${toastError ? "toast-error" : ""}`}
          role={toastError ? "alert" : "status"}
        >
          {toastError ? <CircleHelp size={19} /> : <Check size={19} />}
          <span>{toast}</span>
          <button
            className="icon-button"
            aria-label="Закрыть уведомление"
            onClick={() => setToast("")}
          >
            <X size={16} />
          </button>
        </div>
      )}
      {adding && state && (
        <CommissionModal
          state={state}
          operation={operation}
          onOperation={(id) => {
            setOperationId(id);
            sessionStorage.setItem("matterpod-operation", id);
          }}
          onClose={() => setAdding(false)}
          onToast={notify}
        />
      )}
      {editing && (
        <DeviceEditor
          key={editing.id}
          device={editing}
          rooms={rooms}
          connected={connected}
          onClose={() => setEditId(null)}
          onToast={notify}
        />
      )}
      {system && (
        <Modal
          title="Система MatterPod"
          eyebrow="ЛОКАЛЬНЫЙ ЦЕНТР"
          onClose={() => setSystem(false)}
        >
          <div className="system-visual">
            <Cpu size={40} strokeWidth={1} />
            <span>MATTERPOD CORE</span>
          </div>
          <dl className="system-details">
            <div>
              <dt>Режим работы</dt>
              <dd>{demo ? "Демонстрационный" : "Реальные устройства"}</dd>
            </div>
            <div>
              <dt>Веб-панель</dt>
              <dd>{online ? "На связи" : "Нет соединения"}</dd>
            </div>
            <div>
              <dt>Matter-контроллер</dt>
              <dd>{connected ? "Подключён" : "Недоступен"}</dd>
            </div>
            <div>
              <dt>Подключённые устройства</dt>
              <dd>{devices.length}</dd>
            </div>
            <div>
              <dt>Доступ</dt>
              <dd>Локальная сеть, без пароля</dd>
            </div>
          </dl>
          <div className="instruction">
            <ShieldCheck size={22} />
            <p>
              {demo
                ? "Устройства в этом режиме виртуальные. Все изменения сохраняются отдельно от реальной Matter-сети."
                : "Для подключения откройте совместный доступ Matter в текущей экосистеме. Для Thread нужен существующий Border Router."}
            </p>
          </div>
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
