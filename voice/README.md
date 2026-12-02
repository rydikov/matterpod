# MatterPod Voice

Отдельный сервис локального распознавания голоса: **openWakeWord → Silero VAD → GigaAM v4**. Работает на CPU, без облачного ASR, LLM API, синтеза речи и управления Matter. Существующий MatterPod запускается независимо. Для разработки достаточно Docker и WAV-файлов; микрофон не обязателен.

## Запуск без микрофона

Все команды ниже выполняются из **корня репозитория**. Требуется Docker Compose v2.

```sh
docker compose -f voice/docker-compose.yml build voice

# Отдельная подготовка с интернетом, только один раз для данной версии моделей
docker compose -f voice/docker-compose.yml run --rm prepare-models

# Runtime использует только локальные файлы и внутреннюю Docker-сеть
docker compose -f voice/docker-compose.yml up -d voice
curl --fail http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/status
```

Скачиваются около 255 MB моделей. Образ и Python-зависимости устанавливаются при сборке; модели не включены в образ. Инициализация и проверка SHA-256 выполняются при старте. Если модели отсутствуют/повреждены, API диагностики доступен, `/health` возвращает `503`; автоматических загрузок или mock-распознавания нет. После подготовки перезапустите сервис: `docker compose -f voice/docker-compose.yml restart voice`.

Подготовка идемпотентна: проверенные файлы повторно не скачиваются. Источники, ревизии, размеры и SHA-256 закреплены в `models.lock.json`. Том `matterpod-voice_models` сохраняется между перезапусками. Аудиоисточник по умолчанию `none`: сервис ждёт HTTP-запросов, не пытаясь открыть устройство.

Остановка с сохранением данных:

```sh
docker compose -f voice/docker-compose.yml stop
```

Если сеть требует прокси, передайте его только сборке/подготовке:

```sh
docker compose -f voice/docker-compose.yml build --build-arg HTTP_PROXY --build-arg HTTPS_PROXY voice
docker compose -f voice/docker-compose.yml run --rm -e HTTP_PROXY -e HTTPS_PROXY prepare-models
```

## HTTP API и события

Swagger: `http://127.0.0.1:8000/docs`. Все POST принимают `multipart/form-data` с **одним** полем `file`.

```sh
# Прямое распознавание до 15 секунд, без wake word и VAD
curl --fail-with-body http://127.0.0.1:8000/api/v1/transcribe -F 'file=@command.wav'

# Только проверка wake word
curl --fail-with-body 'http://127.0.0.1:8000/api/v1/wake-word?mode=batch' -F 'file=@wake.wav'

# Полный pipeline: hey jarvis, затем русская команда
curl --fail-with-body 'http://127.0.0.1:8000/api/v1/pipeline?mode=realtime' -F 'file=@wake-and-command.wav'

# События фонового WAV/микрофона, без истории и сохранения текстов
curl --no-buffer http://127.0.0.1:8000/api/v1/events
curl http://127.0.0.1:8000/metrics
```

Результат `/transcribe`: `success`, `text`, `model`, `backend`, `device`, `quantization`, `audio_duration_ms`, `inference_duration_ms`, `rtf`, `queue_duration_ms`, `processing_duration_ms`, `end_reason`. Модель — `gigaam-v4-e2e-rnnt`, backend — `onnx`, точность — `int8_encoder_fp32_decoder` (декодер не квантизован). Время inference включает ASR frontend, ONNX и декодирование, но не ожидание очереди. RTF = inference time / длительность сегмента; меньший результат лучше. Это измерения конкретного запуска, а не обещание скорости на Radxa.

`/wake-word` возвращает `activations` с confidence, названием модели и позицией в аудио. `/pipeline` возвращает `results` — все завершённые команды файла. Причины окончания: `silence`, `max_duration`, `end_of_stream`. Тишина или отсутствие wake word дают успешный ответ с пустым списком. Полный pipeline можно проверить без wake word, установив `wake_word.enabled: false`; endpoint `/wake-word` всегда проверяет детектор.

Ошибки имеют `{ "success": false, "error": { "code": "…", "message": "…" } }`. Неподдерживаемый формат — `415`, неверный WAV — `422`, превышение длительности/размера — `413`, занятый HTTP-тест — `429`, неготовая модель — `503`, тайм-аут распознавания — `504`. Ошибки HTTP-параметров, например неизвестный `mode`, валидирует FastAPI (`422`).

SSE отдаёт события `status`, `state`, `wake_word`, `recognition`, `error`, `source_completed`. Подписка относится к **фоновому источнику**; результаты HTTP-файлов возвращаются только их запросу. Нет replay или сохранённого последнего текста. Медленный SSE-клиент отключается при переполнении своей очереди, не задерживая захват звука. `/status` показывает состояния фонового и HTTP-потока отдельно, без текстов.

API без аутентификации и по умолчанию опубликован только на loopback. При сознательном открытии в LAN (`VOICE_BIND_ADDRESS=0.0.0.0`) учитывайте, что подписчик SSE получает распознанный текст. Внутренняя Docker-сеть изолирует runtime от исходящего интернета; подготовительный сервис использует отдельную обычную сеть. `network_mode: none` также поддерживается для CLI-тестов, но тогда HTTP с хоста недоступен.

## Аудио, состояния и ограничения

Поддерживаются mono/stereo WAV PCM U8/16/24/32 и float32/64, 8–192 кГц. Вход преобразуется в mono PCM 16 кГц s16le; WAV читается через libsndfile, ресемплинг с anti-alias фильтром — SciPy. Микрофон использует потоковый soxr, сохраняющий состояние между фрагментами. Другие контейнеры/сжатые WAV отклоняются.

Источники подают фрагменты по 20 мс. Буферизация адаптирует их к 80 мс openWakeWord и 32 мс Silero. Последний неполный VAD-фрагмент дополняется нулями только для модели; длительность записи считается по действительным отсчётам.

Состояния: `IDLE → WAKE_WORD_DETECTED → WAITING_FOR_SPEECH → RECORDING → RECOGNIZING → COMPLETED → IDLE`. При отключённом wake word первые два состояния пропускаются до ожидания речи. Pre-roll хранится только в RAM; он может включать хвост слова активации. Отдельной модели временных границ wake word и текстового удаления префикса нет.

Batch читает файл без искусственных задержек и последовательно обрабатывает команды. Realtime подаёт фрагменты по часам, имитируя микрофон. В realtime во время ASR вход продолжает читаться, но новые команды игнорируются; после распознавания устаревшие команды не выполняются. Поэтому файл с командами вплотную друг к другу может дать разные результаты batch/realtime. Для повторной команды дождитесь `IDLE`.

На поток допускается одна команда, на сервис — один активный ASR-вызов. HTTP-тест и фоновый источник имеют независимые состояния и используют одну загруженную GigaAM. Допускается один HTTP-аудиотест; очередь ASR ограничена, ожидающая фоновая команда приоритетнее HTTP. Начатое распознавание HTTP не прерывается ради микрофона. Истечение дедлайна или отключение клиента прекращает ONNX run; слот освобождается после завершения native worker.

Максимум загрузки по умолчанию — 32 MiB, тестовый поток — 60 секунд, прямая транскрипция — 15 секунд, записанная команда — 15 секунд. Большие записи разбейте на короткие WAV. Входящие файлы не записываются на диск даже при превышении стандартного порога Starlette для временного файла. Runtime не сохраняет аудио или текст. Логи содержат состояния, confidence и времена; текст включается только явной настройкой `logging.log_transcriptions: true`.

## Настройки

`voice/config.yaml` монтируется read-only. Приоритет: значения по умолчанию → YAML → переменные окружения. Вложенные настройки задаются через `__`, например `VOICE_ASR__THREADS=2`. Неизвестные ключи и неподдерживаемые backend/quantization вызывают ошибку конфигурации. Для применения изменений перезапустите сервис; для новых переменных Compose выполните `up -d --force-recreate voice`.

Compose передаёт с хоста `VOICE_AUDIO__SOURCE`, `VOICE_AUDIO__WAV_PATH`, `VOICE_AUDIO__PLAYBACK`, `VOICE_AUDIO__MICROPHONE_DEVICE`, `VOICE_WAKE_WORD__ENABLED`, `VOICE_ASR__THREADS`, `VOICE_LOGGING__LOG_TRANSCRIPTIONS`, когда они заданы. Остальные настройки изменяются в YAML либо дополнительном Compose override. `VOICE_PORT` меняет внешний порт, внутренний порт контейнера оставляйте `8000`.

Начальные параметры: wake threshold `0.5`, cooldown `1500 мс`; VAD threshold `0.5`, минимальная речь `250 мс`, тишина `800 мс`, максимум `15000 мс`, ожидание `5000 мс`, pre-roll `500 мс`. Новая активация требует снижения score ниже порога и окончания cooldown. ASR — до четырёх CPU threads, тайм-аут `120 с` включая очередь; VAD и wake word — по одному потоку. Настройки RKNN/NPU, GPU и альтернативных ASR-моделей пока отклоняются.

Своя wake-модель: смонтируйте файл read-only в контейнер, задайте `wake_word.model` — её имя и `wake_word.model_path` — путь. Нужна ONNX-модель, совместимая с embedding/frontend openWakeWord. Начальная `hey_jarvis` — **английская** модель; русское слово активации не заявляется.

## Публичные тестовые WAV и пакетная оценка

Загрузка публичных fixtures выполняется **отдельной явной командой**. Это не запись микрофона. Источники и контрольные суммы находятся в `fixtures.lock.json`; особенности лицензий — в `THIRD_PARTY.md`.

```sh
docker compose -f voice/docker-compose.yml run --rm prepare-models python -m voice.fixtures --directory /audio
docker compose -f voice/docker-compose.yml build test

# Быстрые unit/API-тесты, без моделей
docker compose -f voice/docker-compose.yml run --rm test

# Реальные модели + WAV, без исходящей сети
docker compose -f voice/docker-compose.yml run --rm test \
  python -m pytest -c voice/pyproject.toml voice/tests -m integration -q

# WER/CER/RTF, среднее/P95 и peak RAM; тексты по умолчанию не выводятся
docker compose -f voice/docker-compose.yml run --rm test \
  python -m voice.benchmark /audio/references.jsonl
```

Положительный wake-тест использует **официальный upstream пример `hey_mycroft` и соответствующую модель**, подключённую как пользовательскую. Для default `hey_jarvis` проверяются загрузка и отрицательные примеры; положительный WAV с вашим произношением подайте через API. Это не проверка точности `hey_jarvis` в реальном помещении.

Свой manifest — JSONL, по одной строке `{ "audio": "command.wav", "reference": "включи свет на кухне" }`. Пути относительно manifest. Смонтируйте каталог read-only поверх `/audio` через override. CLI нормализует NFKC, регистр, ё→е, пунктуацию и пробелы; CER включает пробелы. WER/CER считаются по суммарным числам ошибок и эталонных слов/символов, не как среднее процентов файлов. Для полностью пустых эталонов знаменатель принимается равным 1. RTF взвешивается по длительности. Прогрев первого примера считается отдельно, затем каждый WAV распознаётся повторно для измерения. Peak RAM — RSS всего процесса с загрузкой и прогревом; данные сервиса и других процессов не включаются. `--include-transcripts` явно разрешает включить эталоны/гипотезы в отчёт; `--output` задаёт файл отчёта.

CLI-проверки выполняются в отдельном процессе и загружают собственную модель: не запускайте benchmark одновременно с рабочим сервисом на малой памяти. Для фонового воспроизведения файла задайте `audio.source: wav`, `audio.wav_path: /audio/russian.wav`, `audio.playback: realtime` и подключитесь к SSE. По EOF поток завершается, процесс API остаётся доступным.

## Физический микрофон на Debian / Radxa

Нужны 64-битная ОС, Docker Engine/Compose и микрофон, видимый ALSA. Для первого аппаратного этапа проще USB Audio Class микрофон; I²S требует настройки драйвера/device tree на хосте.

```sh
# На Linux-хосте: проверить ALSA и получить числовую группу
arecord -l
getent group audio
export VOICE_AUDIO_GID="$(getent group audio | cut -d: -f3)"

# Посмотреть индексы и имена PortAudio устройств
docker compose -f voice/docker-compose.yml -f voice/compose.microphone.yaml \
  run --rm voice python -m voice --list-devices

docker compose -f voice/docker-compose.yml -f voice/compose.microphone.yaml up -d voice
curl --no-buffer http://127.0.0.1:8000/api/v1/events
```

В YAML задайте `microphone_device` (индекс или имя PortAudio), поддерживаемую `capture_sample_rate` и `capture_channels`. По умолчанию захват 48 кГц mono, затем преобразование в 16 кГц. Если устройство поддерживает только stereo — укажите `2`. Не указывайте ALSA-строку `hw:…` как индекс PortAudio; используйте вывод `--list-devices`. Сервис работает как UID/GID 10002, добавляется только группа звукового устройства; `privileged` не нужен. При отключении/переполнении микрофонного потока текущая команда сбрасывается, повторное открытие выполняется с паузой от 1 до 30 секунд.

Docker Desktop на macOS/Windows не предоставляет Linux ALSA `/dev/snd` обычного USB-микрофона хоста. На таких компьютерах используйте HTTP/WAV; микрофон проверяйте на Linux. Сервис не записывает звук для диагностики автоматически.

На Radxa Zero 3W выберите Debian ARM64 и 4–8 ГБ RAM. Проверить `uname -m` (`aarch64`), свободную память, питание и охлаждение. `docker compose ... build voice` собирает нативную архитектуру. Кросс-сборка на компьютере:

```sh
docker buildx build --platform linux/arm64 --target runtime \
  -f voice/Dockerfile -t matterpod-voice:arm64 --load .
```

Модели одинаковые для amd64/arm64: можно подготовить их на компьютере, перенести том `/models` и проверить `python -m voice.models --verify-only --directory /models`. Никакой конвертации RKNN в этом этапе нет. На Radxa отдельно измерьте benchmark и длительную работу микрофона: RTF, peak RAM, температуру/троттлинг, пропуски фрагментов и ложные активации. Сборка и эмуляция ARM64 не подтверждают эти характеристики.

## Разработка и устройство сервиса

Основные интерфейсы находятся в `contracts.py`; источники/преобразование — `audio.py`, нейросетевые адаптеры — `backends.py`, FSM — `pipeline.py`, единый ASR worker — `scheduler.py`, API — `api.py`. Замена модели требует нового адаптера и фабрики, а не переписывания FSM. Моки используются только тестами через dependency injection и не выбираются runtime-конфигурацией.

Для локальной разработки используйте отдельный Python 3.12 venv и системные libsndfile/PortAudio. Установите `voice/requirements.txt`, затем `pip install --no-deps openwakeword==0.6.0`, для тестов — `voice/requirements-test.txt`. Намеренно не устанавливается объявленный openWakeWord Linux dependency `tflite-runtime`: выполняется исключительно ONNX, а TFLite не требуется. `pip check` сообщит об этом известном исключении. Существующее окружение MatterPod менять не требуется. Все аппаратно-зависимые проверки предпочтительно запускать в предоставленном контейнере.

Локально задайте `VOICE_MODELS_DIR` и запускайте `python -m voice --config voice/config.yaml`. Метрики Prometheus не требуют отдельного Prometheus-контейнера. `/metrics` содержит счётчики активаций/команд/ошибок, гистограммы длительностей/RTF, состояния, очередь, RSS, peak RSS и CPU. Один полностью занятый CPU core соответствует 100%; labels не содержат текстов, имён WAV или ID запросов.

## Русские намерения и каталог устройств

После GigaAM сервис передаёт текст локальному `IntentRecognizer`. Он один раз загружает грамматику и каталог и использует `recognize_all` самостоятельной библиотеки Hassil 3.13.1. Для проверки фразы достаточно работающего HTTP-сервиса, даже если аудиомодели ещё не подготовлены. [API Hassil](https://github.com/home-assistant/hassil/blob/v3.13.1/hassil/recognize.py).

```sh
curl -sS http://127.0.0.1:8000/api/v1/intent \
  -H 'Content-Type: application/json' \
  -d '{"text":"Поставь яркость на кухне на пятьдесят процентов"}'
```

```json
{
  "status": "matched",
  "command": {
    "intent": "light.set_brightness",
    "device": "kitchen_light",
    "room": "kitchen",
    "parameters": {"brightness_pct": 50}
  },
  "candidates": []
}
```

| Действие | Пример |
| --- | --- |
| Включение и выключение света | «Включи свет в гостиной», «Погаси ночник» |
| Яркость, 0–100 % | «Сделай свет на кухне на 40 процентов» |
| Цветовая температура, 2000–6500 K цифрами, сотни прописью или именованная настройка | «Поставь цветовую температуру на кухне на 4000 кельвинов», «Установи тёплый свет в спальне» |
| Открытие, закрытие и позиция штор | «Закрой шторы в зале», «Открой шторы в спальне на 50 процентов» (100 % означает полностью открыто) |
| Климат, питание, режим и целевая температура 16–30 °C | «Включи кондиционер», «Переключи кондиционер на обогрев», «Установи температуру в спальне на 22 градуса» |

`/transcribe`, элементы `/pipeline.results` и событие SSE `recognition` содержат дополнительное поле `intent_result` с таким же объектом. RTF по-прежнему измеряет только ASR. При `unknown` поле `command` равно `null`. При `ambiguous` оно также равно `null`, а `candidates` перечисляет разные подходящие команды для уточнения. Например, в стартовом каталоге «погаси лампу» подходит для кухни, спальни и гостиной. Все три исхода получают HTTP 200. Для пустого текста и текста длиннее 512 символов endpoint возвращает 422.

Устройства, комнаты, падежные формы и синонимы редактируются в [catalog.yaml](intents/catalog.yaml), шаблоны команд, числовые диапазоны и режимы — в [ru.yaml](intents/ru.yaml). Каталог содержит примеры локальных устройств. В Compose каталог YAML монтируется только для чтения. После изменения файлов выполните `docker compose -f voice/docker-compose.yml restart voice`.

Для подключения Matter Controller используйте только `status=matched` и сопоставляйте логический ID `device` с реальными node ID и endpoint в контроллере. Текущая интеграция возвращает команду без отправки действий устройствам.
