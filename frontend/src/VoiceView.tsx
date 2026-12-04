import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { AudioLines, Database, Radio } from "lucide-react";

type Command = {
  intent: string; room: string; device: string | null; endpoint_id: number | null;
  device_name: string | null; endpoint_name: string | null; parameters: Record<string, string | number>;
};
type Entry = {
  id: string; at: string; source: string; text: string | null; code: string | null;
  outcome: string; mode: string | null;
  intent: {
    command: Command | null; candidates: Command[];
    handler?: "hassil" | "gigaedge"; parse_duration_ms?: number;
    actions?: { command: Command | null; candidates: Command[]; code: string | null; outcome: string | null }[];
  } | null;
  channels: { device: string; endpoint_id: number; success: boolean; code: string | null }[];
};
type Overview = {
  status: {
    gigaedge?: { ready: boolean; error: string | null };
    ready: boolean; models_ready: boolean; audio_source: string; state: string; http_state: string; http_busy: boolean; background_finished: boolean;
    error: string | null; catalog: { enabled?: boolean; fresh?: boolean; last_success?: string; devices?: number; error?: string };
  };
  wake_word: { enabled: boolean; model: string };
  last_activation: { at: string; source: string } | null;
  entries: Entry[];
};

const sources: Record<string, string> = { microphone: "Микрофон", wav: "Фоновый WAV", http_wav: "Тест WAV", none: "Микрофон отключён" };
const stages: Record<string, string> = {
  WAKE_WORD_DETECTED: "Слово активации обнаружено", WAITING_FOR_SPEECH: "Ожидание речи",
  RECORDING: "Запись команды", RECOGNIZING: "Распознавание команды", COMPLETED: "Команда обработана",
};
const outcomes: Record<string, string> = {
  confirmed: "Выполнено", partial_failure: "Выполнено частично", failed: "Ошибка",
  unconfirmed: "Нет подтверждения", skipped: "Пропущено", diagnostic: "Диагностика",
};
const reasons: Record<string, string> = {
  gigaedge_loading: "GigaEdge загружается", gigaedge_busy: "GigaEdge разбирает другую команду",
  gigaedge_timeout: "Истекло время разбора GigaEdge", gigaedge_unavailable: "GigaEdge недоступна",
  gigaedge_load_failed: "Не удалось загрузить GigaEdge", gigaedge_incomplete: "Модель не завершила разбор",
  unknown_endpoint: "Канал отсутствует в каталоге", target_mismatch: "Цель не совпадает с фразой",
  catalog_changed: "Каталог изменился после разбора",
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
};
const actions: Record<string, string> = {
  "light.room_on": "Включить весь свет", "light.room_off": "Выключить весь свет",
  "light.set_brightness": "Установить яркость", "light.set_color_temperature": "Установить цветовую температуру",
  "cover.open": "Открыть шторы", "cover.close": "Закрыть шторы", "cover.set_position": "Установить положение штор",
  "climate.set_temperature": "Установить температуру", "climate.set_mode": "Переключить режим",
};
const dateFormat = new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
const time = (value: string) => dateFormat.format(new Date(value));
const reason = (code: string) => reasons[code] ?? code;

function describe(cmd: Command) {
  const action = actions[cmd.intent] ?? (cmd.intent.endsWith(".turn_on") ? "Включить" : cmd.intent.endsWith(".turn_off") ? "Выключить" : cmd.intent);
  const params = cmd.parameters;
  const setting = params.brightness_pct != null ? params.brightness_pct + "%" : params.position_pct != null ? params.position_pct + "%" :
    params.color_temperature_k != null ? params.color_temperature_k + " K" : params.temperature_c != null ? params.temperature_c + " °C" : params.mode;
  return [action, cmd.device_name ?? cmd.device, cmd.endpoint_name, cmd.room, setting].filter(Boolean).join(" · ");
}

function Attempt({ entry }: { entry: Entry }) {
  const cmd = entry.intent?.command;
  return <li className="voice-attempt">
    <div className="voice-meta"><time dateTime={entry.at}>{time(entry.at)}</time><span>{sources[entry.source]}</span>
      {entry.mode === "demo" && <span>Демо</span>}
      <strong className={'voice-outcome ' + entry.outcome}>{outcomes[entry.outcome]}</strong>
    </div>
    {entry.text && <p className="voice-phrase">«{entry.text}»</p>}
    {entry.intent?.handler && <p>{entry.intent.handler} · {Math.round(entry.intent.parse_duration_ms ?? 0)} мс</p>}
    {entry.intent?.actions?.length ? <ol>{entry.intent.actions.map((a, i) =>
      <li key={i}>{a.command && describe(a.command)} {a.outcome ? outcomes[a.outcome] : a.command ? "Предложено" : ""}
        {a.code && <> · {reason(a.code)}</>}
        {a.candidates.length > 0 && <ul>{a.candidates.map(c => <li key={JSON.stringify(c)}>{describe(c)}</li>)}</ul>}
      </li>)}</ol> : cmd && <p>{describe(cmd)}</p>}
    {entry.code && <p>{reason(entry.code)}</p>}
    {!entry.intent?.actions?.length && !!entry.intent?.candidates.length && <ul>{entry.intent.candidates.map(c =>
      <li key={JSON.stringify(c)}>{describe(c)}{c.endpoint_id != null && ` (узел ${c.device}, канал ${c.endpoint_id})`}</li>)}</ul>}
    {!!entry.channels.length && <details><summary>Результаты по каналам ({entry.channels.length})</summary>
      <ul>{entry.channels.map(c => <li key={c.device + "/" + c.endpoint_id}>Узел {c.device}, канал {c.endpoint_id} · {c.success ? "Выполнено" : c.code ? reason(c.code) : "Ошибка"}</li>)}</ul>
    </details>}
  </li>;
}

export default function VoiceView() {
  const [data, setData] = useState<Overview | null>(null);
  const [offline, setOffline] = useState(false);
  const list = useRef<HTMLOListElement>(null);
  const follow = useRef(true);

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
        if (!request.signal.aborted) { setData(overview); setOffline(false); }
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

  const entries = data?.entries ?? [];
  const latest = entries[entries.length - 1]?.id;
  useLayoutEffect(() => {
    if (follow.current && list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [latest]);

  const status = data?.status;
  const catalog = status?.catalog;
  const activation = data?.last_activation;
  const activeStage = status && (stages[status.state] ?? (status.http_busy ? stages[status.http_state] ?? "Обработка WAV" : null));
  const idle = status?.background_finished ? "Фоновый WAV обработан" : status?.audio_source === "none" ? "Ожидание WAV" : data?.wake_word.enabled ? "Ожидание слова активации" : "Ожидание речи";
  return <section className="voice-view" aria-label="Голосовой сервис">
    {offline && <p className="connection-warning" role="status">Голосовой сервис недоступен.{data && " Показаны последние полученные данные."}</p>}
    {!offline && !data && <p role="status">Подключаемся к голосовому сервису…</p>}
    {data && status && catalog && <div className="voice-status-grid">
      <section><h2><AudioLines size={17}/> Распознавание</h2>
        <strong>{status.ready ? activeStage ?? idle : "Сервис не готов"}</strong>
        <p>{sources[status.audio_source]}{status.audio_source === "none" && " · доступны тесты WAV"}</p>
        <p>Аудиомодели {status.models_ready ? "готовы" : "не загружены"}</p>
        {status.gigaedge && <p>GigaEdge · {status.gigaedge.ready ? "готова" : reason(status.gigaedge.error ?? "gigaedge_unavailable")}</p>}
        {status.error && <p>{reason(status.error)}</p>}
      </section>
      <section><h2><Radio size={17}/> Активация</h2>
        <strong>{data.wake_word.enabled ? data.wake_word.model.replaceAll("_", " ") : "Детектор отключён"}</strong>
        <p>{activation ? `Последняя: ${time(activation.at)} · ${sources[activation.source]}` : "Активаций ещё не было"}</p>
      </section>
      <section><h2><Database size={17}/> Каталог Matter</h2>
        <strong>{catalog.enabled === false ? "Отключён" : catalog.fresh ? "Синхронизирован" : catalog.last_success ? "Данные устарели" : "Ожидание синхронизации"}</strong>
        {catalog.devices != null && <p>Устройств: {catalog.devices}</p>}
        {catalog.last_success && <p>Обновлён {time(catalog.last_success)}</p>}
        {catalog.error && <p>Ошибка: {reason(catalog.error)}</p>}
      </section>
    </div>}
    <h2>Журнал команд</h2>
    {data && !entries.length && <p className="section-hint">Команд пока нет. Здесь появятся результаты с микрофона и тестовых WAV.</p>}
    {!!entries.length && <ol ref={list} className="voice-journal" aria-label="История голосовых команд" tabIndex={0}
      onScroll={() => { const el = list.current!; follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 8; }}>
      {entries.map(entry => <Attempt key={entry.id} entry={entry}/>)}
    </ol>}
  </section>;
}
