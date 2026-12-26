[Русский](../../README.md) | **English**

<div align="center">

# Antigravity Operator

Plex/Jellyfin library organization that preserves torrent seeding and uses native host GPU encoding.

[![Tests](https://github.com/Retr0xCC/antigravity-operator/actions/workflows/tests.yml/badge.svg)](https://github.com/Retr0xCC/antigravity-operator/actions/workflows/tests.yml)
[![CLI: operate](https://img.shields.io/badge/CLI-operate-blue.svg)](../../bin/operate)
[![Runtime: SBX](https://img.shields.io/badge/Runtime-Docker%20Sandboxes-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/ai/sandboxes/)
[![GPU: VA-API | NVENC](https://img.shields.io/badge/GPU-VA--API%20%7C%20NVENC-ED1C24?logo=amd&logoColor=white)](modes-and-audio.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](../../LICENSE)

</div>

## Why

Releases arrive in inconsistent layouts with external audio tracks, subtitles, fonts, specials, and mixed codecs. Sorting them manually for Jellyfin or Plex wastes time and risks breaking torrent seeding.

- **Adapts to any release layout:** inspects streams with `ffprobe`/`mkvmerge`, verifies canonical titles and episode numbering on IMDb, and maps files into standard `Movies/`, `TV/`, and `Books/` folders.
- **Protects source files:** mounts the disk containing `Downloads/` and `Media/` into the SBX sandbox strictly read-only (`:ro`). Hardlinks (`os.link`) avoid duplicating storage and keep torrents seeding.
- **Reviewable and reversible:** produces `plan.json` and `summary.md` before touching any file, then applies changes on the host with `ffprobe` post-checks and `journal.json` rollback (`undo`).
- **Native host GPU:** runs AV1/HEVC and Opus/AAC transcoding directly on the host GPU without GPU passthrough into microVMs.

## Quick Start

Enable GHCR kit downloads once on the host:

```bash
sbx settings set kit.allowedSources '["docker.io/","dhi.io/","ghcr.io/retr0xcc/"]'
```

```bash
git clone https://github.com/Retr0xCC/antigravity-operator.git
cd antigravity-operator
cp .env.example .env
# Set MEDIA_ROOT=/path/to/disk (containing Downloads/ and Media/)
./bin/operate doctor
./bin/operate plan Downloads/Torrents/SomeShow --mode link
cat ./out/summary.md
./bin/operate apply ./out/plan.json --dry-run
./bin/operate apply ./out/plan.json
```

## Documentation

- [Modes & Audio Compression](modes-and-audio.md) — `link`, `remux`, `compress`, `full`, Opus/AAC options, bitrates, channels, and `apply` overrides.
- [Persistent Sandbox, GPU Queue & Undo](watch-and-undo.md) — `.env` configuration, `--mount-root`, `bin/operate watch`, `sample_seconds`, `journal.json`, and `bin/operate undo`.
- [Troubleshooting](troubleshooting.md) — changing `MEDIA_ROOT`, `--recreate`, `--no-shared-auth`, GPU checks, and safety notes.

## CLI Reference

```bash
./bin/operate doctor                                      # Check environment and .env
./bin/operate plan <source> [--mode link]                 # Generate plan in ./out only
./bin/operate run <source> [--mode compress] [-y]         # Plan + confirmation + apply
./bin/operate apply ./out/plan.json [--dry-run]           # Execute an existing plan on the host
./bin/operate watch --workspace ./workspace               # GPU job queue (jobs/pending -> done)
./bin/operate undo ./out/journal.json [--dry-run]         # Revert changes from journal.json
```
