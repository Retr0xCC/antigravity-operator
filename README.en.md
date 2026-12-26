<div align="center">

# Antigravity Operator

Plex/Jellyfin library organization that preserves torrent seeding and uses native host GPU encoding.

[![CLI: operate](https://img.shields.io/badge/CLI-operate-blue.svg)](bin/operate)
[![Runtime: SBX](https://img.shields.io/badge/Runtime-Docker%20Sandboxes-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/ai/sandboxes/)
[![GPU: VA-API | NVENC](https://img.shields.io/badge/GPU-VA--API%20%7C%20NVENC-ED1C24?logo=amd&logoColor=white)](docs/en/modes-and-audio.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[Русский](README.ru.md) • [Quick Start](#quick-start) • [Docs](docs/en/README.md) • [Codeberg](https://codeberg.org/Retr0xCC/antigravity-operator) • [GitHub](https://github.com/Retr0xCC/antigravity-operator)

</div>

## Why

Releases arrive in inconsistent layouts with external audio tracks, subtitles, fonts, specials, and mixed codecs. Sorting them manually for Jellyfin or Plex wastes time and risks breaking torrent seeding.

- **Adapts to any release layout:** inspects streams with `ffprobe`/`mkvmerge`, verifies canonical titles and episode numbering on IMDb, and maps files into standard `Movies/`, `TV/`, and `Books/` folders.
- **Protects source files:** mounts the disk containing `Downloads/` and `Media/` into the SBX sandbox strictly read-only (`:ro`). Hardlinks (`os.link`) avoid duplicating storage and keep torrents seeding.
- **Reviewable and reversible:** produces `plan.json` and `summary.md` before touching any file, then applies changes on the host with `ffprobe` post-checks and `journal.json` rollback (`undo`).
- **Native host GPU:** runs AV1/HEVC and Opus/AAC transcoding directly on the host GPU without GPU passthrough into microVMs.

## Quick Start

Requirements: Linux/macOS, [Docker Sandboxes (`sbx`)](https://docs.docker.com/ai/sandboxes/), `ffmpeg`/`ffprobe`, optional `mkvtoolnix`, and GHCR kit access enabled once:

```bash
sbx settings set kit.allowedSources '["docker.io/","dhi.io/","ghcr.io/retr0xcc/"]'
```

### 1. Clone and configure the media disk

```bash
git clone https://github.com/Retr0xCC/antigravity-operator.git
cd antigravity-operator
cp .env.example .env
```

Set `MEDIA_ROOT` in `.env` to the disk root containing `Downloads/` and `Media/`:

```dotenv
MEDIA_ROOT=/path/to/disk
```

### 2. Check environment

```bash
./bin/operate doctor
```

Verifies `sbx`, `ffmpeg`/`ffprobe`, `mkvmerge`, host GPU, remote GHCR kits (`media-operator-kit` and `antigravity-shared-kit`), and the presence of `Downloads/` and `Media/`.

### 3. Generate a plan

```bash
# Paths can be relative to MEDIA_ROOT
./bin/operate plan Downloads/Torrents/SomeShow --mode link

# Or compress an existing library folder using host GPU + Opus audio
./bin/operate plan Media/TV/SomeShow --mode compress
```

The first run creates a persistent `media-operator` sandbox with shared Antigravity auth (`antigravity-shared-kit`) and a read-only mount of `MEDIA_ROOT`.

### 4. Review and apply

```bash
cat ./out/summary.md
./bin/operate apply ./out/plan.json --dry-run
./bin/operate apply ./out/plan.json
```

Roll back if needed:

```bash
./bin/operate undo ./out/journal.json
```

## Documentation

| Page | Description |
| :--- | :--- |
| [docs/en/README.md](docs/en/README.md) | Documentation index and workflow summary |
| [docs/en/modes-and-audio.md](docs/en/modes-and-audio.md) | `link`, `remux`, `compress`, `full` modes, Opus/AAC options, bitrates |
| [docs/en/watch-and-undo.md](docs/en/watch-and-undo.md) | Persistent sandbox, `--mount-root`, `operate watch` GPU queue, `sample_seconds`, `undo` |
| [docs/en/troubleshooting.md](docs/en/troubleshooting.md) | Common issues: changing disk root, `--recreate`, `--no-shared-auth`, GPU checks |

## License

[MIT](LICENSE)
