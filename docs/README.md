**Русский** | [English](en/README.md)

# Документация Antigravity Operator

- [Режимы работы и сжатие аудио](modes-and-audio.md) — `link`, `remux`, `compress`, `full`, Opus/AAC, битрейты, каналы и переопределение при `apply`.
- [Постоянная песочница, очередь GPU и откат](watch-and-undo.md) — конфигурация `.env`, `--mount-root`, `bin/operate watch`, `sample_seconds`, `journal.json` и `bin/operate undo`.
- [Диагностика и частые проблемы](troubleshooting.md) — смена `MEDIA_ROOT`, `--recreate`, `--no-shared-auth`, проверка GPU и кодеков.

## Все команды CLI

```bash
./bin/operate doctor                                      # Проверка окружения и .env
./bin/operate plan <source> [--mode link]                 # Только генерация плана в ./out
./bin/operate run <source> [--mode compress] [-y]         # План + подтверждение + применение
./bin/operate apply ./out/plan.json [--dry-run]           # Выполнение готового плана на хосте
./bin/operate watch --workspace ./workspace               # Очередь GPU-задач (jobs/pending -> done)
./bin/operate undo ./out/journal.json [--dry-run]         # Откат изменений по журналу
```
