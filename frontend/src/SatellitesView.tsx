import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Copy, Plus, Radio } from "lucide-react";
import { api } from "./api";
import { Badge, CardActions, Modal, type Tone } from "./ui";

export type Satellite = {
  id: string;
  name: string;
  room: string;
  room_valid: boolean;
  status: "pending" | "online" | "offline";
  last_seen_at: string | null;
};
type Registry = { rooms: string[]; satellites: Satellite[] };
type Dialog = { type: "create" } | { type: "edit" | "delete"; satellite: Satellite } | { type: "key"; key: string };

const statusInfo = {
  pending: { text: "Ожидает подключения", tone: "neutral" },
  online: { text: "В сети", tone: "success" },
  offline: { text: "Не в сети", tone: "warning" },
} satisfies Record<Satellite["status"], { text: string; tone: Tone }>;

const heartbeatTime = new Intl.DateTimeFormat("ru-RU", {
  day: "2-digit", month: "2-digit", year: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

function SatelliteStatus({ status, seenAt }: { status: Satellite["status"]; seenAt: string | null }) {
  const tooltipId = useId();
  const { text, tone } = statusInfo[status];
  return <span className="satellite-status" tabIndex={seenAt ? 0 : undefined}
    aria-describedby={seenAt ? tooltipId : undefined}>
    <Badge tone={tone} dot>{text}</Badge>
    {seenAt && <time id={tooltipId} role="tooltip" dateTime={seenAt}>
      {heartbeatTime.format(new Date(seenAt)).replace(",", "")}
    </time>}
  </span>;
}

function KeyValue({ label, value }: { label?: string; value: string }) {
  const text = useRef<HTMLElement>(null);
  const [copied, setCopied] = useState("");

  async function copy() {
    if (navigator.clipboard) {
      try {
        await navigator.clipboard.writeText(value);
        setCopied("Ключ скопирован.");
        return;
      } catch {
        // HTTP panels on a LAN can still copy from the selection.
      }
    }
    const selection = window.getSelection();
    if (selection && text.current) {
      text.current.focus();
      const range = document.createRange();
      range.selectNodeContents(text.current);
      selection.removeAllRanges();
      selection.addRange(range);
    }
    try {
      if (document.execCommand("copy")) {
        setCopied("Ключ скопирован.");
        return;
      }
    } catch {
      // Leave the selection in place for manual copying.
    }
    setCopied("Скопируйте выделенный ключ вручную.");
  }

  return <div className="satellite-key" role="group" aria-label={label ?? "SATELLITE_KEY"}>
    {label && <span className="satellite-key-label">{label}</span>}
    <div className="satellite-key-value">
      <code className="satellite-key-text" ref={text} tabIndex={0}>{value}</code>
      <button className="icon-button" type="button" onClick={() => void copy()}
        aria-label="Копировать" title="Копировать SATELLITE_KEY"><Copy size={16} aria-hidden="true" /></button>
    </div>
    {copied && <p className="field-hint" role="status">{copied}</p>}
  </div>;
}

function KeyDialog({ value, onClose }: { value: string; onClose: () => void }) {
  return <Modal title="Ключ сателлита" onClose={onClose}>
    <p>Скопируйте ключ в настройки ESP32.</p>
    <KeyValue label="Статический ключ" value={value} />
    <div className="modal-actions">
      <button className="button primary" type="button" onClick={onClose}>Готово</button>
    </div>
  </Modal>;
}

function SatelliteKey({ id }: { id: string }) {
  const path = `/satellites/${id}/key`;
  const [key, setKey] = useState<string>();
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    api<{ static_key: string }>(path).then(({ static_key }) => {
      if (active) setKey(static_key);
    }).catch(() => {
      if (active) setError(true);
    });
    return () => { active = false; };
  }, [path, attempt]);

  if (error) return <div className="satellite-key">
    <p className="field-hint">Не удалось загрузить ключ.</p>
    <button className="button secondary" onClick={() => { setError(false); setAttempt(value => value + 1); }}>Повторить</button>
  </div>;
  if (key === undefined) return <p className="field-hint" role="status">Загрузка SATELLITE_KEY…</p>;
  return <KeyValue value={key} />;
}

export function useSatelliteRegistry(showStatus: boolean) {
  const [data, setData] = useState<Registry | null>(null);
  const [connectionError, setConnectionError] = useState(false);
  const [version, setVersion] = useState(0);
  const interval = showStatus ? 2000 : 10000;

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const response = await fetch("/api/satellites", {
          cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(6000)]),
        });
        if (!response.ok) throw new Error();
        const registry: Registry = await response.json();
        if (!controller.signal.aborted) {
          setData(registry);
          setConnectionError(false);
        }
      } catch {
        if (!controller.signal.aborted) setConnectionError(true);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, interval);
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [interval, version]);

  return { data, connectionError, refresh: () => setVersion(value => value + 1) };
}

export default function SatellitesView({ data, connectionError, refresh }: {
  data: Registry | null;
  connectionError: boolean;
  refresh: () => void;
}) {
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [name, setName] = useState("");
  const [room, setRoom] = useState("");
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState("");
  const addButton = useRef<HTMLButtonElement>(null);
  const roomLabelId = useId();

  function open(next: Dialog) {
    setFormError("");
    setName("satellite" in next ? next.satellite.name : "");
    setRoom("satellite" in next ? next.satellite.room : "");
    setDialog(next);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!dialog || dialog.type === "key" || saving) return;
    setFormError("");
    setSaving(true);
    try {
      if (dialog.type === "create") {
        const created = await api<Satellite & { static_key: string }>("/satellites", "POST", { name, room });
        setDialog({ type: "key", key: created.static_key });
      } else if (dialog.type === "edit") {
        await api(`/satellites/${dialog.satellite.id}`, "PATCH", { name, room });
        setDialog(null);
      } else {
        await api(`/satellites/${dialog.satellite.id}`, "DELETE");
        setDialog(null);
        requestAnimationFrame(() => addButton.current?.focus());
      }
      refresh();
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "Не удалось выполнить действие.");
    } finally {
      setSaving(false);
    }
  }

  const rooms = data?.rooms ?? [];
  const close = () => { if (!saving) setDialog(null); };

  return <section aria-label="Сателлиты">
    {connectionError && <p role="status" className="connection-warning">Не удалось обновить список сателлитов.</p>}
    <div className="device-toolbar">
      <button ref={addButton} className="button primary" disabled={!rooms.length} onClick={() => open({ type: "create" })}>
        <Plus size={17} aria-hidden="true" /> Добавить сателлит
      </button>
      {data && !rooms.length && <p className="section-hint">Сначала назначьте комнату устройству Matter.</p>}
    </div>
    {!data && !connectionError && <p role="status">Загрузка списка сателлитов…</p>}
    {data && !data.satellites.length && <div className="empty-state">
      <Radio size={24} aria-hidden="true" />
      <p>Сателлитов пока нет.</p>
    </div>}
    <div className="device-grid satellite-grid">
      {data?.satellites.map(satellite => <article key={satellite.id} className="device-card satellite-card">
          <div className="satellite-header">
            <div className="satellite-heading">
              <div className="satellite-identity">
                <span className="device-icon"><Radio size={18} aria-hidden="true" /></span>
                <h2>{satellite.name}</h2>
              </div>
              <SatelliteStatus status={satellite.status} seenAt={satellite.last_seen_at} />
            </div>
            <CardActions label={`Действия сателлита «${satellite.name}»`} onSelect={type => open({ type, satellite })} />
          </div>
          <p className="device-room">{satellite.room}</p>
          {!satellite.room_valid && <p className="satellite-room-warning">Комната недоступна. Выберите другую комнату для голосовых команд.</p>}
          <SatelliteKey id={satellite.id} />
        </article>)}
    </div>
    {dialog?.type === "key" && <KeyDialog value={dialog.key} onClose={close} />}
    {dialog && dialog.type !== "key" && <Modal
      title={dialog.type === "create" ? "Добавить сателлит" : dialog.type === "edit" ? "Изменить сателлит" : "Удалить сателлит"}
      onClose={close}>
      <form onSubmit={save}>
        {dialog.type === "delete" ? <p>Удалить «{dialog.satellite.name}»? Ключ сателлита перестанет действовать.</p> : <>
          <label>Имя<input value={name} onChange={event => setName(event.target.value)} maxLength={80} required /></label>
          <label><span id={roomLabelId}>Комната</span>
            <select aria-labelledby={roomLabelId} value={room} onChange={event => setRoom(event.target.value)} required>
              <option value="" disabled>Выберите комнату</option>
              {room && !rooms.includes(room) && <option value={room}>{room} (недоступна)</option>}
              {rooms.map(value => <option key={value}>{value}</option>)}
            </select>
          </label>
        </>}
        {formError && <p className="error" role="alert">{formError}</p>}
        <div className="modal-actions">
          <button className="button secondary" type="button" onClick={close} disabled={saving}>Отмена</button>
          <button className={`button ${dialog.type === "delete" ? "danger" : "primary"}`} disabled={saving}>
            {dialog.type === "delete" ? "Удалить" : "Сохранить"}
          </button>
        </div>
      </form>
    </Modal>}
  </section>;
}
