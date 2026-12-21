# MatterPod

MatterPod распознаёт речь локально и управляет устройствами Matter.

![Схема обработки голосовой команды в MatterPod](docs/matterpod-voice-diagram.png)

## Основные функции

- Управление устройствами Matter. В панели можно назначать комнаты, включать устройства и менять яркость и цветовую температуру у совместимых устройств.
- Принимает голосовые команды с микрофона, из WAV-файла или с сателлита ReSpeaker ESP32-S3.
- Показывает результат выполнения команды в журнале «Голос».

## Деморежим

Деморежим создаёт виртуальные лампы и розетку.

Из корня проекта запустите команды. Для первой загрузки голосовых моделей нужен интернет.

```sh
docker compose -f compose.demo.yaml build voice
docker compose -f compose.demo.yaml run --rm prepare-models
docker compose -f compose.demo.yaml up -d --build
```

Откройте [панель MatterPod](http://localhost:8080). На вкладке «Голос» дождитесь сообщения «Аудиомодели готовы».

Включите «Орбитальный свет» на вкладке «Устройства». 
Запишите слово «Алиса», короткую паузу и команду «Выключи свет в гостиной» в один файл. Сохраните его в корне проекта как `wake-and-command.wav` в формате WAV PCM 16 кГц, моно, 16 бит. Для Mac OS можно использовать скрипт send.sh, который сам генерирует wav.

## Отправка WAV

Отправьте запись на MatterPod.

```sh
curl -fsS 'http://127.0.0.1:8000/api/v1/pipeline?execute=true' \
  -F 'file=@wake-and-command.wav'
```

Проверьте результат «Выполнено» во вкладке «Голос». На вкладке «Устройства» проверьте, что лампа в гостиной выключена.

### Эмуляция сателлита

На вкладке «Сателлиты» выберите «Добавить сателлит». Введите имя и выберите комнату «Гостиная». Скопируйте `SATELLITE_KEY` из карточки.

Включите лампу перед повторной проверкой. Укажите ключ из карточки в `MATTERPOD_SATELLITE_KEY`.

```sh
export MATTERPOD_URL=http://127.0.0.1:8080
export MATTERPOD_SATELLITE_KEY='<ключ из карточки>'
./send-satellite.sh heartbeat
./send-satellite.sh wake-and-command.wav 1
```

Где 1 это `X-Request-ID`. Его нужно увеличивать, если интервалы меньше 5 минут.

После `heartbeat` в карточке появится статус «В сети». После отправки WAV проверьте результат во вкладке «Голос».

| `status` | Значение |
| --- | --- |
| `confirmed` | MatterPod получил подтверждение всех действий. |
| `partial_failure` | MatterPod получил подтверждение части действий. |
| `unconfirmed` | Итог команды неизвестен. |
| `failed` | При обработке или выполнении команды возникла ошибка. |
| `skipped` | MatterPod пропустил команду. Например, `wake_not_detected` означает, что сервис не распознал слово активации. |

При ошибке поле `code` уточняет причину. Если запрос завершился таймаутом, повторите тот же WAV с `X-Request-ID` из вывода скрипта. 

### ReSpeaker ESP32-S3

Для проверки с ReSpeaker замените `192.168.1.20` на IP-адрес компьютера с MatterPod.

```sh
DEMO_BIND_ADDRESS=192.168.1.20 docker compose -f compose.demo.yaml up -d
```

Укажите адрес панели `http://192.168.1.20:8080` и `SATELLITE_KEY` в настройках ESP32. Используйте тот же IP-адрес, что в команде запуска.

## Запуск на Debian с микрофоном (Обязательно должен быть включен ipv6)

Для запуска нужны Docker и USB-микрофон. Подключите микрофон к компьютеру с Debian и проверьте, что он появился в выводе `arecord -l` (утилита из пакета `alsa-utils`).

При первом запуске скачайте голосовые модели:

```sh
docker compose build voice
docker compose run --rm prepare-models
```

Укажите группу для доступа к микрофону и запустите MatterPod:

```sh
export VOICE_AUDIO_GID="$(getent group audio | cut -d: -f3)"
docker compose -f compose.yaml -f voice/compose.microphone.yaml up -d --build
```

Откройте вкладку «Голос» по адресу `http://<IP-адрес Debian>:8080/voice`. Дождитесь готовности аудиомоделей и проверьте, что источником указан «Микрофон». Скажите «Алиса», сделайте короткую паузу и произнесите команду для подключённого устройства, например «Включи свет в гостиной». Результат появится в журнале команд.

### Настройки Matter-сервера в .env

Если файла `.env` ещё нет, создайте его из [шаблона](.env.example).

```sh
cp .env.example .env
```

Docker Compose читает настройки из `.env` в корне проекта.

- `MATTER_INTERFACE` — сетевой интерфейс Matter, например `enp6s0`. Пустое значение включает автоматический выбор.
- `MATTER_ENABLE_TEST_NET_DCL` — разрешение тестовых сертификатов. По умолчанию `false`.
- `MATTER_LOG_LEVEL` — уровень журнала Matter-сервера. По умолчанию `critical`. Для диагностики используйте `info`.

Для подключения моста с тестовыми сертификатами, например Wiren Board Matter Bridge, укажите в `.env` следующие значения.

```dotenv
MATTER_ENABLE_TEST_NET_DCL=true
MATTER_LOG_LEVEL=info
```

Если Matter-сервер уже запущен, пересоздайте его контейнер после изменения `.env`. Данные подключённых устройств сохранятся.

```sh
export VOICE_AUDIO_GID="$(getent group audio | cut -d: -f3)"
docker compose -f compose.yaml -f voice/compose.microphone.yaml up -d --force-recreate matter-server
```

Проверьте журнал Matter-сервера командой `docker logs --tail 100 matterpod-matter-server-1`.
