**Русский** | [English](en/watch-and-undo.md)

# Постоянная песочница, очередь GPU и откат

## Конфигурация диска (`.env`)

`sbx` не позволяет менять точки монтирования после создания песочницы. Поэтому в `.env` задаётся общий корень диска `MEDIA_ROOT`, содержащий соседние каталоги `Downloads/` и `Media/`. Он монтируется в `/media/input:ro` один раз.

```dotenv
# Обязательно: корень диска с папками Downloads/ и Media/
MEDIA_ROOT=/path/to/disk

# Опционально (по умолчанию ${MEDIA_ROOT}/Downloads и ${MEDIA_ROOT}/Media)
# DOWNLOADS_DIR=/path/to/disk/Downloads
# MEDIA_DIR=/path/to/disk/Media

# Опционально
# SANDBOX_NAME=media-operator
# SHARED_AUTH=true
```

При запуске `plan`/`run` путь `source` можно указывать относительно `MEDIA_ROOT` (например, `Downloads/Show` или `Media/TV/Show`). В `host_profile.json` передаётся конкретный `sandbox_input_path`, поэтому агент сканирует только нужную подпапку, а не весь диск.

Для разового переопределения корня используйте `--mount-root /другой/путь`.

## Автоматическое переиспользование и флаги песочницы

- По умолчанию создаётся и переиспользуется постоянная песочница `media-operator` (останавливается/стартует автоматически через `sbx exec`).
- Используются только удалённые киты из GHCR:
  - `ghcr.io/retr0xcc/media-operator-kit:latest`
  - `ghcr.io/retr0xcc/antigravity-shared-kit:latest` (общий Google OAuth и `settings.json`)
- `--no-shared-auth` — отключить `antigravity-shared-kit` и изолировать авторизацию.
- `--recreate` — пересоздать постоянную песочницу (нужно после смены `MEDIA_ROOT` или обновления китов).
- `--ephemeral` — одноразовый режим (`sbx run --rm`).
- `--headless` — запуск без TUI с автоматическим выходом после генерации плана.
- `--sandbox-name <name>` — отдельное имя песочницы.

## Очередь GPU-задач (`bin/operate watch`)

Во втором терминале на хосте:

```bash
cd antigravity-operator
./bin/operate watch --workspace ./workspace
```

Агент может отправлять декларативные JSON-задачи (без произвольных shell-команд) в `workspace/jobs/pending/<id>.json` и читать результат из `workspace/jobs/done/<id>.json` (`status`, `logs`, `errors`, `journal`, `probe`).

Допустимые типы задач: `probe`, `verify`, `link`, `remux`, `transcode`, `plan`.

Для быстрого теста параметров сжатия указывайте `"sample_seconds": 30` и отдельный путь назначения (`src != dst`).

Ограничение корней задаётся автоматически из `workspace/host_profile.json`, либо явно через `--allow-input` и `--allow-output`.

## Post-check и откат (`journal.json` / `undo`)

После каждого `remux` / `transcode` выполняется проверка через `ffprobe` (число видео/аудио/субтитров и допуск по длительности; для `sample_seconds` длительность не проверяется).

Все изменения записываются в `<out>/journal.json` (резервные копии перезаписываемых файлов сохраняются в `.trash/`).

```bash
# Предпросмотр отката
./bin/operate undo ./out/journal.json --dry-run

# Выполнить откат
./bin/operate undo ./out/journal.json
```
