[Русский](../troubleshooting.md) | **English**

# Troubleshooting

## Sandbox does not see the new disk after changing `MEDIA_ROOT`

Mount points in `sbx` are fixed at creation time. After updating `MEDIA_ROOT` in `.env`, recreate `media-operator`:

```bash
./bin/operate plan Downloads/SomeShow --recreate
```

With `antigravity-shared-kit` enabled, recreating does not require signing in to Google again.

## `sbx` refuses to pull kits from `ghcr.io`

Allow GHCR once on the host:

```bash
sbx settings set kit.allowedSources '["docker.io/","dhi.io/","ghcr.io/retr0xcc/"]'
```

## Verify `.env` layout and GPU

```bash
./bin/operate doctor
```

Checks `sbx`, `ffmpeg`/`ffprobe`, `mkvmerge`, detected GPU (`/dev/dri/renderD128` for VA-API or NVIDIA NVENC), and the presence of `MEDIA_ROOT`, `Downloads/`, and `Media/`.

## Isolate Google auth from other sandboxes

Pass `--no-shared-auth` (with `--recreate` if the sandbox already exists) or set `SHARED_AUTH=false` in `.env`.

## `sample_seconds` error when `src == dst`

Sample encodes explicitly refuse in-place overwrite so original files cannot be truncated — use a separate `dst`.

## Source file safety

`MEDIA_ROOT` is mounted at `/media/input:ro`, so the agent cannot alter, move, or delete files inside `Downloads/` or `Media/`. Mutations run only on the host via `bin/operate apply`, confirmation in `bin/operate run`, or the restricted `bin/operate watch` worker.
