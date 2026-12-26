[Русский](../watch-and-undo.md) | **English**

# Persistent Sandbox, GPU Queue & Undo

## Disk Configuration (`.env`)

`sbx` does not allow changing mount points after sandbox creation. Set `MEDIA_ROOT` in `.env` to the shared disk root containing sibling `Downloads/` and `Media/` folders. It is mounted once at `/media/input:ro`.

```dotenv
# Required: disk root containing Downloads/ and Media/
MEDIA_ROOT=/path/to/disk

# Optional (defaults to ${MEDIA_ROOT}/Downloads and ${MEDIA_ROOT}/Media)
# DOWNLOADS_DIR=/path/to/disk/Downloads
# MEDIA_DIR=/path/to/disk/Media

# Optional
# SANDBOX_NAME=media-operator
# SHARED_AUTH=true
```

When running `plan`/`run`, `source` may be relative to `MEDIA_ROOT` (e.g. `Downloads/Show` or `Media/TV/Show`). `host_profile.json` records `sandbox_input_path` so the agent inspects only that target folder instead of the entire disk.

Use `--mount-root /other/path` for a one-off override.

## Sandbox Reuse & Flags

- By default, a persistent `media-operator` sandbox is created and reused (`sbx exec` starts it automatically when stopped).
- Remote GHCR kits only:
  - `ghcr.io/retr0xcc/media-operator-kit:latest`
  - `ghcr.io/retr0xcc/antigravity-shared-kit:latest` (shared Google OAuth and `settings.json`)
- `--no-shared-auth` — disable `antigravity-shared-kit` and isolate auth.
- `--recreate` — recreate the persistent sandbox (needed after changing `MEDIA_ROOT` or updating kits).
- `--ephemeral` — one-shot mode (`sbx run --rm`).
- `--headless` — run without TUI and exit automatically after generating the plan.
- `--sandbox-name <name>` — custom sandbox name.

## GPU Job Queue (`bin/operate watch`)

In a second terminal on the host:

```bash
cd antigravity-operator
./bin/operate watch --workspace ./workspace
```

The agent submits declarative JSON jobs (no arbitrary shell commands) to `workspace/jobs/pending/<id>.json` and reads results from `workspace/jobs/done/<id>.json` (`status`, `logs`, `errors`, `journal`, `probe`).

Allowed job types: `probe`, `verify`, `link`, `remux`, `transcode`, `plan`.

Use `"sample_seconds": 30` with a separate destination (`src != dst`) for fast encoding checks.

Root boundaries come from `workspace/host_profile.json`, or explicitly via `--allow-input` and `--allow-output`.

## Post-Check & Rollback (`journal.json` / `undo`)

Every `remux` / `transcode` is verified with `ffprobe` (video/audio/subtitle counts and duration tolerance; duration is skipped for `sample_seconds`).

All mutations are recorded in `<out>/journal.json` (overwritten files are backed up under `.trash/`).

```bash
# Preview rollback
./bin/operate undo ./out/journal.json --dry-run

# Apply rollback
./bin/operate undo ./out/journal.json
```
