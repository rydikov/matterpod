import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEventHandler } from "react";
import { AudioLines, ChevronDown, Database, Radio, RadioTower, RotateCcw, Search, SlidersHorizontal } from "lucide-react";
import type { Satellite } from "./SatellitesView";
import { Badge, type Tone } from "./ui";

type Command = {
  intent: string; room: string; device: string | null; endpoint_id: number | null;
  device_name: string | null; endpoint_name: string | null; parameters: Record<string, string | number>;
};
type Action = { command: Command | null; candidates: Command[]; code: string | null; outcome: string | null };
type Channel = {
  device: string; endpoint_id: number; success: boolean; code: string | null;
  device_name?: string | null; endpoint_name?: string | null;
};
type GigaEdgeResponse = {
  clause: string | null;
  expected_calls: number;
  text?: string | null;
  calls: {
    call: unknown;
    device_name: string | null;
    endpoint_name: string | null;
    room: string | null;
    decision: string | null;
  }[] | null;
};
type Entry = {
  id: string; at: string; source: string; text: string | null; code: string | null;
  source_name?: string; source_room?: string;
  outcome: string; mode: string | null;
  intent: {
    command: Command | null; candidates: Command[];
    handler?: "hassil" | "gigaedge"; parse_duration_ms?: number; code?: string | null;
    actions?: Action[];
  } | null;
  channels: Channel[];
  gigaedge_diagnostics?: GigaEdgeResponse[];
};
type Overview = {
  status: {
    gigaedge?: { ready: boolean; error: string | null };
    ready: boolean; models_ready: boolean; audio_source: string; state: string; http_state: string; http_busy: boolean; background_finished: boolean;
    error: string | null; catalog: { enabled?: boolean; fresh?: boolean; last_success?: string; devices?: number; rooms?: string[]; error?: string };
  };
  wake_word: { enabled: boolean; model: string };
  last_activation: { at: string; source: string; source_name?: string; source_room?: string } | null;
  entries: Entry[];
};

const sources: Record<string, string> = { microphone: "Микрофон", wav: "Фоновый WAV", http_wav: "Тест WAV", satellite: "Сателлит", none: "Микрофон отключён" };
const stages: Record<string, string> = {
  WAKE_WORD_DETECTED: "Слово активации обнаружено", WAITING_FOR_SPEECH: "Ожидание речи",
  RECORDING: "Запись команды", RECOGNIZING: "Распознавание команды", COMPLETED: "Команда обработана",
};
const outcomes: Record<string, string> = {
  confirmed: "Выполнено", partial_failure: "Выполнено частично", failed: "Ошибка",
  unconfirmed: "Нет подтверждения", skipped: "Пропущено", diagnostic: "Диагностика",
  proposed: "Предложено", unknown: "Результат неизвестен",
};
const parsers = { hassil: "Hassil", gigaedge: "GigaEdge" };
const journalOutcomes = ["confirmed", "partial_failure", "failed", "unconfirmed", "skipped", "diagnostic"];
const outcomeTones: Record<string, Tone> = {
  confirmed: "success", partial_failure: "warning", failed: "danger",
  unconfirmed: "warning", diagnostic: "accent", proposed: "accent",
};
const reasons: Record<string, string> = {
  gigaedge_loading: "GigaEdge загружается", gigaedge_busy: "GigaEdge разбирает другую команду",
  gigaedge_timeout: "Истекло время разбора GigaEdge", gigaedge_unavailable: "GigaEdge недоступна",
  gigaedge_load_failed: "Не удалось загрузить GigaEdge", gigaedge_incomplete: "Модель не завершила разбор",
  unknown_endpoint: "Канал отсутствует в каталоге", target_mismatch: "Цель не совпадает с фразой",
  catalog_changed: "Каталог изменился после разбора",
  group_restricted: "Не удалось однозначно применить ограничение группы",
  ambiguous: "Несколько подходящих каналов", unknown: "Команда не распознана", unsupported: "Действие не поддерживается",
  wake_not_detected: "Активация не обнаружена", speech_start_timeout: "Истекло время ожидания речи",
  no_speech: "Речь не обнаружена", max_duration: "Превышена длительность команды", catalog_unavailable: "Каталог недоступен",
  microphone_disconnected: "Микрофон отключился", microphone_unavailable: "Микрофон недоступен",
  source_failed: "Ошибка источника звука", audio_overflow: "Переполнена очередь микрофона",
  empty_audio: "Пустая запись", audio_too_long: "Запись слишком длинная", invalid_audio: "Некорректный WAV",
  invalid_upload: "Неверный формат загрузки", upload_too_large: "Превышен размер файла",
  unsupported_audio: "Формат аудио не поддерживается", models_corrupt: "Нарушена целостность моделей",
  recognition_timeout: "Истекло время распознавания", recognition_failed: "Ошибка распознавания",
  models_not_ready: "Аудиомодели ещё не готовы", wake_model_invalid: "Некорректная модель активации",
  partial_failure: "Часть каналов не выполнила команду", command_timeout: "Истекло время ожидания подтверждения",
  wake_word_required: "Для выполнения нужно слово активации", matter_disabled: "Управление Matter отключено",
  models_missing: "Модели не подготовлены", model_load_failed: "Ошибка загрузки моделей",
  test_busy: "Другой WAV уже обрабатывается", device_unavailable: "Устройство недоступно",
  mcp_unconfirmed: "Нет ответа от контроллера", command_unconfirmed: "Контроллер не подтвердил действие",
  invalid_confirmation: "Контроллер вернул неполное подтверждение",
  room_not_found: "Комната не найдена", no_matching_endpoints: "Нет подходящих каналов",
  clarification_required: "Уточните, что выключить или включить", empty_transcript: "Распознавание не вернуло текст",
  source_changed: "Настройки сателлита изменились", source_unavailable: "Не удалось проверить настройки сателлита",
  internal_error: "Внутренняя ошибка контроллера",
};
const actions: Record<string, string> = {
  "light.room_on": "Включить весь свет", "light.room_off": "Выключить весь свет",
  "light.set_brightness": "Установить яркость", "light.set_color_temperature": "Установить цветовую температуру",
  "cover.open": "Открыть шторы", "cover.close": "Закрыть шторы", "cover.set_position": "Установить положение штор",
  "climate.set_temperature": "Установить температуру", "climate.set_mode": "Переключить режим",
};
const dateFormat = new Intl.DateTimeFormat("ru-RU", {
  day: "2-digit", month: "2-digit", year: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
function time(value: string) {
  const { day, month, year, hour, minute, second } = Object.fromEntries(
    dateFormat.formatToParts(new Date(value)).map(part => [part.type, part.value]),
  );
  return `${day}.${month}.${year} ${hour}:${minute}:${second}`;
}
const reason = (code: string) => reasons[code] ?? code;

function actionLabel(cmd: Command) {
  const action = actions[cmd.intent] ?? (cmd.intent.endsWith(".turn_on") ? "Включить" : cmd.intent.endsWith(".turn_off") ? "Выключить" : cmd.intent);
  const params = cmd.parameters;
  const setting = params.brightness_pct != null ? params.brightness_pct + "%" : params.position_pct != null ? params.position_pct + "%" :
    params.color_temperature_k != null ? params.color_temperature_k + " K" : params.temperature_c != null ? params.temperature_c + " °C" : params.mode;
  return [action, setting].filter(Boolean).join(" ");
}

function deviceLabel(target: { device: string | null; device_name?: string | null }) {
  return target.device_name || (target.device != null ? `Узел ${target.device}` : null);
}

function endpointLabel(target: { endpoint_id: number | null; endpoint_name?: string | null }) {
  return target.endpoint_name || (target.endpoint_id != null ? `Канал ${target.endpoint_id}` : null);
}

function Outcome({ status }: { status: string }) {
  return <Badge tone={outcomeTones[status]}>{outcomes[status] ?? outcomes.unknown}</Badge>;
}

function searchText(entry: Entry) {
  const commands = [entry.intent?.command, ...(entry.intent?.candidates ?? [])];
  for (const step of entry.intent?.actions ?? []) commands.push(step.command, ...step.candidates);
  return [
    entry.text, entry.source_name, entry.source_room,
    ...commands.flatMap(command => command ? [deviceLabel(command), endpointLabel(command), command.room] : []),
    ...entry.channels.flatMap(channel => [deviceLabel(channel), endpointLabel(channel)]),
  ].join(" ").toLocaleLowerCase("ru");
}

function Candidates({ commands }: { commands: Command[] }) {
  if (!commands.length) return null;

  return <details className="voice-details">
    <summary>Подходящие устройства ({commands.length})</summary>
    <ul className="voice-detail-list">
      {commands.map(cmd => {
        const device = deviceLabel(cmd);
        const location = [endpointLabel(cmd), cmd.room].filter(Boolean).join(" · ");
        return <li className="voice-detail-row" key={JSON.stringify(cmd)}>
          <div>
            <strong>{device ?? actionLabel(cmd)}</strong>
            {location && <p>{location}</p>}
          </div>
          {device && <span>{actionLabel(cmd)}</span>}
        </li>;
      })}
    </ul>
  </details>;
}

function ChannelResults({ channels }: { channels: Channel[] }) {
  const succeeded = channels.filter(channel => channel.success).length;

  return <details className="voice-details">
    <summary>
      Результаты по каналам <span>Выполнено {succeeded} из {channels.length}</span>
    </summary>
    <ul className="voice-detail-list">
      {channels.map(channel => {
        const uncertain = channel.code === "command_timeout" || channel.code === "command_unconfirmed";
        const status = channel.success ? "confirmed" : uncertain ? "unconfirmed" : "failed";
        return <li className="voice-detail-row" key={`${channel.device}/${channel.endpoint_id}`}>
          <div>
            <strong>{deviceLabel(channel)}</strong>
            <p>{endpointLabel(channel)}</p>
            {channel.code && <p>{reason(channel.code)}</p>}
          </div>
          <Outcome status={status} />
        </li>;
      })}
    </ul>
  </details>;
}

function GigaEdgeDiagnostics({ responses, code }: { responses: GigaEdgeResponse[]; code?: string | null }) {
  const error = code ? reason(code) : "Ответ модели недоступен";

  return <details className="voice-details">
    <summary>Диагностика GigaEdge</summary>
    {!responses.length && <p className="voice-attempt-reason">{error}</p>}
    {responses.map(({ clause, calls, expected_calls, text }, index) => <div className="voice-diagnostic-response" key={index}>
      {clause && <strong>«{clause}»</strong>}
      {text && <div className="voice-diagnostic-reply">
        <strong>Реплика пользователю</strong>
        <p>{text}</p>
      </div>}
      {calls === null ? <p className="voice-attempt-reason">{error}</p> : <>
        {calls.length !== expected_calls && <p className="voice-attempt-reason">
          Вызовов от модели — {calls.length}, ожидалось — {expected_calls}.{" "}
          {calls.some(call => call.decision === "accepted")
            ? `Принято — ${calls.filter(call => call.decision === "accepted").length}.`
            : "Список пропущен."}
        </p>}
        {!!calls.length && <ul className="voice-detail-list">
          {calls.map(({ call, device_name, endpoint_name, room, decision }, callIndex) => {
            const target = [device_name, endpoint_name, room].filter(Boolean).join(" · ");

            return <li className="voice-diagnostic-call" key={callIndex}>
              {target && <strong>{target}</strong>}
              {decision && <p>{decision === "accepted" ? "Принят при разборе" : reason(decision)}</p>}
              <pre>{JSON.stringify(call, null, 2)}</pre>
            </li>;
          })}
        </ul>}
      </>}
    </div>)}
  </details>;
}

function ActionRow({ step, status, groupDevices }: { step: Action; status: string; groupDevices: string | null }) {
  const cmd = step.command;
  const roomAction = cmd?.intent === "light.room_on" || cmd?.intent === "light.room_off";
  const device = cmd && (roomAction ? groupDevices : deviceLabel(cmd));
  const endpoint = cmd && endpointLabel(cmd);
  const cause = step.code && step.code !== status ? reason(step.code) : null;

  return <li className="voice-action">
    <div className="voice-action-summary">
      {cmd ? <>
        <strong className="voice-action-name">{actionLabel(cmd)}</strong>
        {device && <div className="voice-target">
          <strong>{device}</strong>
          {endpoint && <p>{endpoint}</p>}
        </div>}
        {cmd.room && <span className="voice-room">{cmd.room}</span>}
      </> : cause && <strong className="voice-action-cause">{cause}</strong>}
      <Outcome status={status} />
    </div>
    {cmd && cause && <p className="voice-action-note">{cause}</p>}
    <Candidates commands={step.candidates} />
  </li>;
}

const Attempt = memo(function Attempt({ entry }: { entry: Entry }) {
  const intent = entry.intent;
  const steps = intent?.actions?.length ? intent.actions : intent?.command
    ? [{ command: intent.command, candidates: [], code: null, outcome: null }]
    : [];
  const code = entry.code ?? intent?.code;
  const title = entry.text ? `«${entry.text}»` : code ? reason(code) : "Команда без расшифровки";
  const showReason = entry.text && code && code !== entry.outcome && !steps.some(step => step.code === code);
  const handler = intent?.handler ? parsers[intent.handler] : null;
  const duration = intent?.parse_duration_ms;
  const devices = [...new Map(entry.channels.map(channel => [channel.device, deviceLabel(channel)])).values()];
  const moreDevices = devices.length > 3 ? ` и ещё ${devices.length - 3}` : "";
  const groupDevices = devices.length ? devices.slice(0, 3).join(", ") + moreDevices : null;
  const defaultActionStatus = entry.outcome === "diagnostic" ? "proposed"
    : steps.length === 1 || entry.outcome === "skipped" ? entry.outcome : "unknown";
  const titleId = `voice-attempt-${entry.id}`;

  return <li className="voice-attempt" data-entry-id={entry.id}>
    <article aria-labelledby={titleId}>
      <header className="voice-attempt-header">
        <h3 className="voice-phrase" id={titleId}>{title}</h3>
        <Outcome status={entry.outcome} />
        <div className="voice-meta">
          <time dateTime={entry.at}>{time(entry.at)}</time>
          <span>{entry.source_name ? `Сателлит «${entry.source_name}»` : sources[entry.source] ?? entry.source}</span>
          {entry.source_room && <span>Комната сателлита: {entry.source_room}</span>}
          {entry.mode === "demo" && <Badge tone="accent">Демо</Badge>}
        </div>
      </header>
      {handler && <div className="voice-parse">
        <h4 className="voice-phase">Разбор</h4>
        <strong>{handler}</strong>
        {duration != null && Number.isFinite(duration) && <span>{Math.round(duration)} мс</span>}
      </div>}
      {showReason && <p className="voice-attempt-reason">{reason(code)}</p>}
      {(steps.length > 0 || entry.channels.length > 0) && <section className="voice-execution">
        <h4 className="voice-phase">{entry.outcome === "diagnostic" ? "Действия" : "Выполнение"}</h4>
        {steps.length > 0 && <ol className="voice-actions">
          {steps.map((step, index) => <ActionRow
            key={index}
            step={step}
            status={step.outcome ?? (step.command ? defaultActionStatus : "skipped")}
            groupDevices={groupDevices}
          />)}
        </ol>}
        {entry.channels.length > 0 && <ChannelResults channels={entry.channels} />}
      </section>}
      {entry.gigaedge_diagnostics && <GigaEdgeDiagnostics responses={entry.gigaedge_diagnostics} code={intent?.code} />}
      <Candidates commands={steps.length ? [] : intent?.candidates ?? []} />
    </article>
  </li>;
});

export default function VoiceView({ satellites, satelliteError, onSatellitesClick }: {
  satellites: Satellite[] | undefined;
  satelliteError: boolean;
  onSatellitesClick: MouseEventHandler<HTMLAnchorElement>;
}) {
  const [data, setData] = useState<Overview | null>(null);
  const [offline, setOffline] = useState(false);
  const [query, setQuery] = useState("");
  const [parser, setParser] = useState("");
  const [outcome, setOutcome] = useState("");
  const [filtersOpen, setFiltersOpen] = useState(false);
  const list = useRef<HTMLOListElement>(null);
  const latestReceived = useRef<string | undefined>(undefined);
  const anchor = useRef<{ id: string | undefined; offset: number } | null>(null);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    let current: AbortController | undefined;
    const stop = () => { clearTimeout(timer); current?.abort(); };
    const poll = async () => {
      const request = new AbortController();
      current = request;
      try {
        const res = await fetch("/api/voice/overview", { signal: AbortSignal.any([request.signal, AbortSignal.timeout(6000)]), cache: "no-store" });
        if (!res.ok) throw new Error("unavailable");
        const overview: Overview = await res.json();
        if (request.signal.aborted) return;
        const latest = overview.entries.at(-1)?.id;
        const journal = list.current;
        if (latest !== latestReceived.current && journal) {
          const headerBottom = document.querySelector(".topbar")?.getBoundingClientRect().bottom ?? 0;
          if (journal.getBoundingClientRect().top < headerBottom) {
            const visible = Array.from(journal.children).find(
              child => child.getBoundingClientRect().bottom > headerBottom,
            ) as HTMLElement | undefined;
            anchor.current = visible
              ? { id: visible.dataset.entryId, offset: visible.getBoundingClientRect().top }
              : null;
          }
        }
        latestReceived.current = latest;
        setData(previous => {
          // Entries are immutable once recorded. Keep their references across polls.
          const known = new Map(previous?.entries.map(entry => [entry.id, entry]));
          return { ...overview, entries: overview.entries.map(entry => known.get(entry.id) ?? entry) };
        });
        setOffline(false);
      } catch {
        if (!request.signal.aborted) setOffline(true);
      } finally {
        if (!request.signal.aborted) timer = setTimeout(poll, 2000);
      }
    };
    const visibility = () => { stop(); if (!document.hidden) void poll(); };
    visibility();
    document.addEventListener("visibilitychange", visibility);
    return () => { stop(); document.removeEventListener("visibilitychange", visibility); };
  }, []);

  const allEntries = data?.entries;
  const entries = useMemo(() => {
    const words = query.toLocaleLowerCase("ru").trim().split(/\s+/).filter(Boolean);
    return [...(allEntries ?? [])].reverse().filter(entry => {
      if (parser && entry.intent?.handler !== parser) return false;
      if (outcome && entry.outcome !== outcome) return false;
      if (!words.length) return true;
      const searchable = searchText(entry);
      return words.every(word => searchable.includes(word));
    });
  }, [allEntries, query, parser, outcome]);

  useLayoutEffect(() => {
    const position = anchor.current;
    anchor.current = null;
    const journal = list.current;
    if (!journal || !position) return;
    const card = Array.from(journal.children).find(child => (child as HTMLElement).dataset.entryId === position.id);
    if (card) window.scrollBy(0, card.getBoundingClientRect().top - position.offset);
  }, [entries]);

  const status = data?.status;
  const catalog = status?.catalog;
  const activation = data?.last_activation;
  const activeStage = status && (stages[status.state] ?? (status.http_busy ? stages[status.http_state] ?? "Обработка WAV" : null));
  const idle = status?.background_finished ? "Фоновый WAV обработан" : status?.audio_source === "none" ? "Ожидание WAV" : data?.wake_word.enabled ? "Ожидание слова активации" : "Ожидание речи";
  const satelliteStatus = satellites?.length
    ? `В сети: ${satellites.filter(satellite => satellite.status === "online").length} из ${satellites.length}`
    : satellites ? "Сателлитов пока нет" : satelliteError ? "Список недоступен" : "Загрузка списка…";
  const filtersActive = Number(Boolean(parser)) + Number(Boolean(outcome));
  const isFiltering = Boolean(query.trim()) || filtersActive > 0;
  return <section className="voice-view" aria-label="Голосовой сервис">
    {offline && <p className="connection-warning" role="status">Голосовой сервис недоступен.{data && " Показаны последние полученные данные."}</p>}
    <div className="voice-status-grid">
      {data && status && catalog && <>
        <section><h2><AudioLines size={17} aria-hidden="true" /> Распознавание</h2>
          <strong>{status.ready ? activeStage ?? idle : "Сервис не готов"}</strong>
          <p>{sources[status.audio_source]}{status.audio_source === "none" && " · доступны тесты WAV"}</p>
          <p>Аудиомодели {status.models_ready ? "готовы" : "не загружены"}</p>
          {status.gigaedge && <p>GigaEdge · {status.gigaedge.ready ? "готова" : reason(status.gigaedge.error ?? "gigaedge_unavailable")}</p>}
          {status.error && <p>{reason(status.error)}</p>}
        </section>
        <section><h2><Radio size={17} aria-hidden="true" /> Активация</h2>
          <strong>{data.wake_word.enabled ? data.wake_word.model.replaceAll("_", " ") : "Детектор отключён"}</strong>
          <p>{activation ? `Последняя: ${time(activation.at)} · ${activation.source_name ?? sources[activation.source]}` : "Активаций ещё не было"}</p>
        </section>
        <section><h2><Database size={17} aria-hidden="true" /> Каталог Matter</h2>
          <strong>{catalog.enabled === false ? "Отключён" : catalog.fresh ? "Синхронизирован" : catalog.last_success ? "Данные устарели" : "Ожидание синхронизации"}</strong>
          {catalog.devices != null && <p>Устройств: {catalog.devices}</p>}
          {!!catalog.rooms?.length && <p>Комнаты: {catalog.rooms.join(", ")}</p>}
          {catalog.last_success && <p>Обновлён {time(catalog.last_success)}</p>}
          {catalog.error && <p>Ошибка: {reason(catalog.error)}</p>}
        </section>
      </>}
      <section aria-labelledby="voice-satellites-title">
        <h2 id="voice-satellites-title"><RadioTower size={17} aria-hidden="true" /> Сателлиты</h2>
        <strong>{satelliteStatus}</strong>
        {satellites && satelliteError && <p>Показаны последние данные</p>}
        <p><a className="voice-status-link" href="/satellites" aria-label="Открыть список сателлитов"
          onClick={onSatellitesClick}>Открыть список</a></p>
      </section>
    </div>
    <section className="journal-section" aria-labelledby="journal-title">
      <header className="journal-header">
        <h2 id="journal-title">Журнал команд</h2>
        {allEntries && <span className="journal-count">
          {isFiltering ? `Записей: ${entries.length} из ${allEntries.length}` : `Записей: ${allEntries.length}`}
        </span>}
      </header>
      {data && <div className="journal-toolbar">
        <label className="search journal-search">
          <Search size={16} aria-hidden="true" />
          <input type="search" aria-label="Поиск по журналу" placeholder="Фраза, устройство или комната"
            value={query} onChange={event => setQuery(event.target.value)} />
        </label>
        <button className="button secondary journal-filter-toggle" aria-expanded={filtersOpen} aria-controls="journal-filters"
          onClick={() => setFiltersOpen(open => !open)}>
          <SlidersHorizontal size={16} aria-hidden="true" />
          Фильтры{filtersActive > 0 && ` (${filtersActive})`}
        </button>
        <div id="journal-filters" className="journal-filters" data-open={filtersOpen}>
          <label className="select-wrap">
            <select aria-label="Разборщик" value={parser} onChange={event => setParser(event.target.value)}>
              <option value="">Все разборщики</option>
              {Object.entries(parsers).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select>
            <ChevronDown size={13} aria-hidden="true" />
          </label>
          <label className="select-wrap">
            <select aria-label="Исход команды" value={outcome} onChange={event => setOutcome(event.target.value)}>
              <option value="">Все исходы</option>
              {journalOutcomes.map(id => <option key={id} value={id}>{outcomes[id]}</option>)}
            </select>
            <ChevronDown size={13} aria-hidden="true" />
          </label>
          <button className="button secondary" disabled={!isFiltering} onClick={() => {
            setQuery("");
            setParser("");
            setOutcome("");
          }}><RotateCcw size={15} aria-hidden="true" /> Сбросить</button>
        </div>
      </div>}
      {!offline && !data && <div className="empty-state" role="status">Подключаемся к голосовому сервису…</div>}
      {data && !entries.length && <div className="empty-state">
        <AudioLines size={24} aria-hidden="true" />
        <p>{allEntries?.length ? "По этим фильтрам ничего не найдено." : "Команд пока нет."}</p>
      </div>}
      {!!entries.length && <ol ref={list} className="voice-journal" aria-label="История голосовых команд">
        {entries.map(entry => <Attempt key={entry.id} entry={entry} />)}
      </ol>}
    </section>
  </section>;
}
