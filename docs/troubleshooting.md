**Русский** | [English](en/troubleshooting.md)

# Диагностика и частые проблемы

## Песочница не видит новый диск после смены `MEDIA_ROOT`

Точки монтирования в `sbx` фиксируются при создании песочницы. После изменения `MEDIA_ROOT` в `.env` пересоздайте `media-operator`:

```bash
./bin/operate plan Downloads/SomeShow --recreate
```

Благодаря `antigravity-shared-kit` повторный вход в Google при `--recreate` не требуется.

## `sbx` не скачивает киты из `ghcr.io`

Один раз добавьте GHCR в список разрешённых источников:

```bash
sbx settings set kit.allowedSources '["docker.io/","dhi.io/","ghcr.io/retr0xcc/"]'
```

## Проверка структуры `.env` и GPU

```bash
./bin/operate doctor
```

Проверяет наличие `sbx`, `ffmpeg`/`ffprobe`, `mkvmerge`, обнаруженный GPU (`/dev/dri/renderD128` для VA-API или NVIDIA NVENC), а также существование `MEDIA_ROOT`, `Downloads/` и `Media/`.

## Нужно изолировать Google-авторизацию от других песочниц

Передайте `--no-shared-auth` (вместе с `--recreate`, если песочница уже создана) либо укажите `SHARED_AUTH=false` в `.env`.

## Ошибка `sample_seconds` при `src == dst`

Тестовое кодирование с `sample_seconds` специально запрещает перезапись исходного файла — указывайте отдельный `dst`.

## Проверка прав и исходников

Каталог `MEDIA_ROOT` примонтирован в `/media/input:ro`, поэтому агент не может изменять, перемещать или удалять файлы внутри `Downloads/` и `Media/`. Все изменения применяются только на хосте после явного вызова `bin/operate apply` (или подтверждения в `bin/operate run`) либо через ограниченный `bin/operate watch`.
