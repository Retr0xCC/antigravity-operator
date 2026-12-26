**English** | [Русский](README.ru.md)

# Antigravity Operator

> Lightweight host launcher and plan executor for Plex/Jellyfin libraries ([TRaSH Guides](https://trash-guides.info/Hardlinks/Hardlinks-and-Instant-Moves/)), built to work with an isolated Docker Sandbox (SBX) Mixin Kit.

[![CLI: operate](https://img.shields.io/badge/CLI-operate-blue.svg)](bin/operate)
[![Base: antigravity-sbx-patched](https://img.shields.io/badge/Base-antigravity--sbx--patched-blueviolet.svg)](https://github.com/Retr0xCC/antigravity-sbx-patched)
[![Runtime: Docker Sandboxes (SBX)](https://img.shields.io/badge/Runtime-Docker%20Sandboxes%20(SBX)-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/)
[![GPU: AMD AV1 & NVIDIA NVENC](https://img.shields.io/badge/GPU-AMD%20AV1%20%7C%20NVENC-ED1C24?logo=amd&logoColor=white)](#hardware-gpu-acceleration)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

---

## Architecture: RO Sandbox → Plan → Native Host Execution

The previous monolithic container model has been replaced with a clean two-phase pipeline:

```text
 ┌────────────────────────────────────────────────────────────────────────┐
 │ 1. PLANNING PHASE (Docker Sandbox microVM / SBX Kit)                   │
 │    - Raw torrent downloads mounted strictly READ-ONLY (:ro)            │
 │    - Agent (agy) inspects streams via ffprobe and mkvmerge             │
 │    - Outbound network locked to strict metadata allowlist              │
 │    - Writes output plan to dedicated RW folder: plan.json, summary.md  │
 └───────────────────────────────────┬────────────────────────────────────┘
                                     │
                                     ▼
 ┌────────────────────────────────────────────────────────────────────────┐
 │ 2. EXECUTION PHASE (Native Host execution with user permissions)       │
 │    - Human reviews clear summary.md before applying                    │
 │    - Host runner safely executes plan.json (shell=False)               │
 │    - Declarative queue jobs/pending -> jobs/done (operate watch)       │
 │    - ffprobe post-check + journal.json / operate undo                  │
 │    - Zero-copy hardlinks (os.link) per TRaSH Guides                    │
 │    - Native hardware GPU transcoding (AMD VA-API AV1/HEVC, NVENC)      │
 │    - Continuous torrent seeding remains uninterrupted                  │
 └────────────────────────────────────────────────────────────────────────┘
```

---

## Quick Start

### 1. Configure Storage Disk (`.env`)
Copy `.env.example` to `.env` and point `MEDIA_ROOT` at your disk containing sibling `Downloads/` and `Media/` folders:
```bash
cp .env.example .env
# Edit .env:
# MEDIA_ROOT=/path/to/disk
bin/operate doctor
```
The persistent `media-operator` sandbox mounts `MEDIA_ROOT` once as `/media/input:ro` (using remote GHCR kits: `ghcr.io/retr0xcc/media-operator-kit:latest` and `ghcr.io/retr0xcc/antigravity-shared-kit:latest`).

### 2. Full Workflow (Plan + Review + Interactive Apply)
```bash
# Relative to MEDIA_ROOT (or pass an absolute path inside MEDIA_ROOT)
bin/operate run Downloads/Torrents/Sousou_no_Frieren --dest /path/to/disk/Media/TV
```

### 3. Step-by-Step Workflow
```bash
# 1. Generate plan in the persistent media-operator sandbox
bin/operate plan Downloads/Torrents/Sousou_no_Frieren --out ./out

# 2. Review summary
cat ./out/summary.md

# 3. Apply verified plan on host (writes journal.json + .trash/ backups)
bin/operate apply ./out/plan.json

# 4. Roll back if needed
bin/operate undo ./out/journal.json
```

### 4. Persistent Sandbox & Host GPU Job Queue (`bin/operate watch`)
By default, `plan` and `run` reuse a persistent named SBX sandbox (`media-operator`) with `MEDIA_ROOT` mounted read-only at `/media/input:ro` and shared Google auth via `antigravity-shared-kit` (`--no-shared-auth` disables it, `--recreate` rebuilds it, `--ephemeral` restores legacy `--rm`).
To run native host GPU transcoding and `ffprobe` checks interactively without GPU passthrough into microVM:
```bash
bin/operate watch --workspace ./workspace
```
Drop declarative JSON jobs (`probe`, `verify`, `link`, `remux`, `transcode`, `plan` — no arbitrary shell) into `workspace/jobs/pending/<id>.json` and read results (`status`, `logs`, `errors`, `journal`, `probe`) from `workspace/jobs/done/<id>.json`. Pass `"sample_seconds": 30` (with `src != dst`) for a fast test encode.
