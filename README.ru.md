[English](README.en.md) | **Русский**

# Antigravity Operator

> Тонкий хостовый лаунчер и исполнитель планов медиатеки Plex/Jellyfin ([TRaSH Guides](https://trash-guides.info/Hardlinks/Hardlinks-and-Instant-Moves/)), работающий в связке с изолированным Docker Sandbox (SBX) Mixin Kit.

[![CLI: operate](https://img.shields.io/badge/CLI-operate-blue.svg)](bin/operate)
[![Base: antigravity-sbx-patched](https://img.shields.io/badge/Base-antigravity--sbx--patched-blueviolet.svg)](https://github.com/Retr0xCC/antigravity-sbx-patched)
[![Runtime: Docker Sandboxes (SBX)](https://img.shields.io/badge/Runtime-Docker%20Sandboxes%20(SBX)-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/)
[![GPU: AMD AV1 & NVIDIA NVENC](https://img.shields.io/badge/GPU-AMD%20AV1%20%7C%20NVENC-ED1C24?logo=amd&logoColor=white)](#аппаратное-ускорение-gpu)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## Новая архитектура: RO-песочница → План → Нативное исполнение на хосте

Старая модель прямого запуска тяжёлого Docker-контейнера с GPU-пробросом, root-правами и перезаписью файлов на хосте заменена на чистую двухфазную архитектуру:

```text
 ┌────────────────────────────────────────────────────────────────────────┐
 │ 1. ФАЗА АНАЛИЗА (Docker Sandbox microVM / SBX Kit)                     │
 │    - Исходные файлы торрентов монтируются строго в READ-ONLY (:ro)    │
 │    - Агент (agy) анализирует кодеки через ffprobe и mkvmerge           │
 │    - Сеть ограничена строгим allowlist (TMDb, IMDb, Wikipedia, Books) │
 │    - Вывод в отдельную RW-папку: plan.json, summary.md, apply.sh       │
 └───────────────────────────────────┬────────────────────────────────────┘
                                     │
                                     ▼
 ┌────────────────────────────────────────────────────────────────────────┐
 │ 2. ФАЗА ПРИМЕНЕНИЯ (Нативно на хосте под правами пользователя)         │
 │    - Человек видит понятный отчет summary.md перед запуском            │
 │    - Хостовый раннер безопасно выполняет plan.json (shell=False)       │
 │    - Декларативная очередь jobs/pending -> jobs/done (operate watch)   │
 │    - Post-check через ffprobe + journal.json / operate undo            │
 │    - Жесткие ссылки (os.link) для TRaSH Guides без дублирования места  │
 │    - Нативное GPU-кодирование (AMD VA-API AV1/HEVC, NVIDIA NVENC)      │
 │    - Торренты продолжают непрерывно раздаваться                        │
 └────────────────────────────────────────────────────────────────────────┘
```

### Преимущества новой архитектуры:
1. **100% безопасность исходных файлов:** Медиа-каталог примонтирован в `:ro`. Агент физически не способен удалить, испортить или переместить ни одного скачанного файла.
2. **Никаких проблем с UID/GID и OAuth-томами:** Вся сессия агента и токены изолированы внутри SBX, а применение плана происходит от вашего реального пользователя на хосте.
3. **Нативный GPU хоста:** Кодирование видео (AV1/HEVC) запускается локально без виртуализации, эмуляции драйверов и возни с `/dev/dri` внутри контейнера.
4. **Защита от шелл-инъекций:** План выполняется напрямую через системные вызовы Python (`os.link`, `os.makedirs`, `subprocess.run(shell=False)`). Спецсимволы в именах релизов (`$()`, кавычки, амперсанды) безопасны.

---

## Быстрый старт

### 1. Настройка диска (`.env`) и проверка окружения
Скопируй `.env.example` в `.env` и укажи `MEDIA_ROOT` — корень диска с папками `Downloads/` и `Media/`:
```bash
cp .env.example .env
# В .env:
# MEDIA_ROOT=/path/to/disk
bin/operate doctor
```
Проверит наличие Docker / SBX, хостовых инструментов (`ffmpeg`, `mkvmerge`), GPU, удалённых китов из `ghcr.io` (`media-operator-kit` и `antigravity-shared-kit`) и наличие `Downloads/` + `Media/` внутри `MEDIA_ROOT`.

### 2. Полный цикл (Планирование + Интерактивное подтверждение)
```bash
# Путь можно задавать относительно MEDIA_ROOT (или абсолютный внутри MEDIA_ROOT)
bin/operate run Downloads/Torrents/Sousou_no_Frieren --dest /path/to/disk/Media/TV
```
1. Примонтирует `MEDIA_ROOT` в постоянную песочницу `media-operator` строго в `:ro` (`/media/input:ro`), а в промпте укажет только целевую подпапку.
2. Выведет в терминал красивую таблицу из `out/summary.md`.
3. Спросит: `Do you want to apply this plan on the host now? [y/N]`.
4. При подтверждении создаст структуру каталогов и жесткие ссылки `os.link`.

### 3. Раздельные шаги (Только план или Только применение)
```bash
# 1. Сгенерировать план в постоянной песочнице media-operator
bin/operate plan Downloads/Torrents/Sousou_no_Frieren --out ./out

# 2. Изучить сгенерированный отчет
cat ./out/summary.md

# 3. Применить готовый план на хосте (пишет journal.json + бэкапы в .trash/)
bin/operate apply ./out/plan.json

# 4. Откатить изменения при необходимости
bin/operate undo ./out/journal.json
```

### 4. Постоянная песочница и живая очередь GPU (`bin/operate watch`)
По умолчанию `plan`/`run` переиспользуют постоянную песочницу `media-operator` с RO-монтированием `MEDIA_ROOT` и общей Google-авторизацией через `antigravity-shared-kit` (`--no-shared-auth` отключает, `--recreate` пересоздаст, `--ephemeral` вернёт одноразовый режим `--rm`).
Чтобы агент внутри SBX мог запускать GPU-кодирование и `ffprobe`-проверку прямо в ходе сессии (без проброса GPU в microVM), запусти на хосте:
```bash
bin/operate watch --workspace ./workspace
```
Агент кладёт декларативные JSON-задачи (`probe`, `verify`, `link`, `remux`, `transcode`, `plan`, без произвольного shell) в `workspace/jobs/pending/<id>.json` и читает результат (`status`, `logs`, `errors`, `journal`, `probe`) из `workspace/jobs/done/<id>.json`. Для тестового фрагмента можно передать `"sample_seconds": 30` (при `src != dst`).

---

## Режимы работы (`--mode`)

| Режим | Действие | Перекодирование? | Исходные файлы | Результат |
| :--- | :--- | :--- | :--- | :--- |
| **`link`** *(по умолчанию)* | Жесткие ссылки (`os.link`) | Нет (0 CPU) | Не тронуты | Раздельные файлы видео, дорожек и субтитров |
| **`remux`** | Объединение видео + внешних дорожек и шрифтов в `.mkv` | Нет (`-c copy`) | Не тронуты | Единый монолитный `.mkv` на серию |
| **`compress`** | Аппаратное сжатие в AV1/HEVC + аудио в Opus по умолчанию | Да (GPU хоста) | Не тронуты | Сжатый файл (откат, если размер вырос) |
| **`full`** | Ремукс всех дорожек **И** аппаратное сжатие (видео + Opus) | Да (GPU хоста) | Не тронуты | Единый сжатый `.mkv` файл |

### Сжатие аудио в режимах `compress` / `full`
По умолчанию в режимах `compress` и `full` аудио сжимается в **Opus** (`--audio-codec opus`) с автоподбором битрейта и автоматическим пропуском уже компактных дорожек (`opus` или низкобитрейтные `aac`/`mp3`):
* `--audio-codec opus` *(по умолчанию)* — лучшее сжатие (автобитрейт: 128k для стерео, 224k для 5.1, 256k для 7.1; автоматически нормализует `5.1(side)` → `5.1` для стабильной работы `libopus`, отлично для `mpv-shim` и современных браузеров).
* `--audio-codec aac` — максимальная совместимость со всеми браузерами (автобитрейт: 160k для стерео, 320k для 5.1).
* `--audio-codec copy` — оставить исходное аудио без перекодирования.
* `--audio-bitrate <value>` — явный битрейт (например, `128k` или `192k`).
* `--audio-channels 2` — опциональный даунмикс многоканального звука в стерео (удобно для просмотра в браузере).

```bash
# Пример: сжать видео в AV1 и аудио в Opus (включено по умолчанию)
bin/operate run Media/TV/SomeShow --mode compress

# При необходимости оставить исходное аудио без сжатия
bin/operate run Media/TV/SomeShow --mode compress --audio-codec copy

# Или применить/переопределить сжатие аудио на уже сгенерированном плане
bin/operate apply ./out/plan.json --audio-codec opus
```

---

## Аппаратное ускорение GPU

Хостовый лаунчер автоматически опрашивает хост перед запуском планирования:
* **AMD Radeon (RX 7000 / RDNA 3):** аппаратный энкодер `av1_vaapi` или `hevc_vaapi`.
* **NVIDIA GeForce (RTX 40+ / Ampere / Turing):** аппаратный энкодер `av1_nvenc` или `hevc_nvenc`.
* **Intel Arc / UHD:** аппаратный энкодер `av1_vaapi` или `hevc_vaapi`.
* **CPU fallback:** программный энкодер `libx265`.

---

## Структура проекта

```text
antigravity-operator/
├── bin/
│   └── operate                # Единый CLI-интерфейс
├── core/
│   ├── cli.py                 # Диспетчер команд CLI
│   ├── gpu.py                 # Полноценный хостовый детектор GPU
│   ├── launcher.py            # Постоянная SBX-песочница и host_profile.json
│   ├── plan.py                # Безопасный раннер plan.json, post-check и undo
│   └── watcher.py             # Декларативный воркер очереди jobs/pending -> done
├── kits/
│   └── media-operator/        # Mixin Kit для antigravity-sbx-patched
│       ├── spec.yaml          # Декларация кита и сетевой allowlist
│       ├── AGENTS.md          # Инструкции агенту (SOP Jellyfin/Plex)
│       └── Dockerfile         # Предварительно запеченные ffmpeg/mkvtoolnix
├── recipes/                   # Оригинальные рецепты и SOP
└── tests/
    └── test_compatibility.py  # Набор тестов совместимости и безопасности
```
