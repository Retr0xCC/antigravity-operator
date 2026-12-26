<div align="center">

# Antigravity Operator

Организация медиатеки Plex/Jellyfin с сохранением раздач и нативным GPU-кодированием на хосте.

[![Tests](https://github.com/Retr0xCC/antigravity-operator/actions/workflows/tests.yml/badge.svg)](https://github.com/Retr0xCC/antigravity-operator/actions/workflows/tests.yml)
[![CLI: operate](https://img.shields.io/badge/CLI-operate-blue.svg)](bin/operate)
[![Runtime: SBX](https://img.shields.io/badge/Runtime-Docker%20Sandboxes-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/ai/sandboxes/)
[![GPU: VA-API | NVENC](https://img.shields.io/badge/GPU-VA--API%20%7C%20NVENC-ED1C24?logo=amd&logoColor=white)](docs/modes-and-audio.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[English](docs/en/README.md) • [Быстрый старт](#быстрый-старт) • [Документация](docs/README.md) • [Codeberg](https://codeberg.org/Retr0xCC/antigravity-operator) • [GitHub](https://github.com/Retr0xCC/antigravity-operator)

</div>

## Зачем

Раздачи и личные архивы приходят в произвольной структуре: разные схемы именования, внешние дорожки, субтитры, шрифты, спецвыпуски и нестандартные кодеки. Ручная сортировка для Jellyfin или Plex занимает время и ломает раздачу торрентов.

- **Адаптивность к любым раздачам:** агент анализирует файлы (`ffprobe`, `mkvmerge`), сверяет названия и нумерацию сезонов с IMDb и формирует единую структуру `Movies/`, `TV/`, `Books/`.
- **Сохранность исходников:** диск с `Downloads/` и `Media/` монтируется в песочницу SBX только на чтение (`:ro`). Хардлинки (`os.link`) не дублируют место и не останавливают раздачи.
- **Предсказуемый результат и откат:** сначала генерируется план (`plan.json` и читаемый `summary.md`), применение выполняется нативно на хосте с `ffprobe`-проверкой и журналом для отката (`undo`).
- **Нативный GPU хоста:** перекодирование (AV1/HEVC + Opus/AAC) выполняется напрямую на видеокарте хоста без проброса GPU в microVM.

## Быстрый старт

Требования: Linux/macOS, [Docker Sandboxes (`sbx`)](https://docs.docker.com/ai/sandboxes/), `ffmpeg`/`ffprobe`, `mkvtoolnix` (опционально) и разрешённый источник китов GHCR (один раз):

```bash
sbx settings set kit.allowedSources '["docker.io/","dhi.io/","ghcr.io/retr0xcc/"]'
```

### 1. Клонирование и настройка диска

```bash
git clone https://github.com/Retr0xCC/antigravity-operator.git
cd antigravity-operator
cp .env.example .env
```

Укажите в `.env` путь к корню диска с подпапками `Downloads/` и `Media/`:

```dotenv
MEDIA_ROOT=/path/to/disk
```

### 2. Проверка окружения

```bash
./bin/operate doctor
```

Команда проверит `sbx`, `ffmpeg`/`ffprobe`, `mkvmerge`, GPU, доступность китов `ghcr.io/retr0xcc/media-operator-kit:latest` и `ghcr.io/retr0xcc/antigravity-shared-kit:latest`, а также наличие `Downloads/` и `Media/`.

### 3. Подготовка плана

```bash
# Путь можно задавать относительно MEDIA_ROOT
./bin/operate plan Downloads/Torrents/SomeShow --mode link

# Или для уже существующей папки в библиотеке со сжатием видео и аудио
./bin/operate plan Media/TV/SomeShow --mode compress
```

При первом запуске создаётся постоянная песочница `media-operator` с общими учётными данными Antigravity (`antigravity-shared-kit`) и `:ro`-монтированием `MEDIA_ROOT`.

### 4. Проверка и применение

```bash
cat ./out/summary.md
./bin/operate apply ./out/plan.json --dry-run
./bin/operate apply ./out/plan.json
```

При необходимости изменения откатываются командой:

```bash
./bin/operate undo ./out/journal.json
```

## Документация

| Раздел | Описание |
| :--- | :--- |
| [docs/README.md](docs/README.md) | Оглавление и общий порядок работы |
| [docs/modes-and-audio.md](docs/modes-and-audio.md) | Режимы `link`, `remux`, `compress`, `full`, настройка Opus/AAC и битрейтов |
| [docs/watch-and-undo.md](docs/watch-and-undo.md) | Постоянная песочница, `--mount-root`, очередь `operate watch`, `sample_seconds`, откат `undo` |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Частые проблемы: смена диска, `--recreate`, `--no-shared-auth`, права и GPU |

## Лицензия

[MIT](LICENSE)
