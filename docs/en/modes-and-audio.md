[Русский](../modes-and-audio.md) | **English**

# Modes & Audio Compression

## Operating Modes (`--mode`)

| Mode | Action | Re-encode | Source Files | Output |
| :--- | :--- | :--- | :--- | :--- |
| `link` *(default)* | Hardlinks (`os.link`) | No | Untouched | Original files organized under `Movies/` / `TV/` / `Books/` |
| `remux` | Mux video, external audio, subtitles, and fonts into `.mkv` | No (`-c copy`) | Untouched | Single `.mkv` per item/episode |
| `compress` | Host GPU video encoding (AV1/HEVC) and audio compression (Opus default) | Yes | Untouched | Compressed file (reverted if output is larger) |
| `full` | Mux external tracks and compress video/audio | Yes | Untouched | Single compressed `.mkv` |

## Video Options

- `--quality`, `-q` — target quality: defaults to `85` for `av1_vaapi` (0–255 scale) and `28` for other encoders (HEVC/NVENC/CPU).
- `--max-bitrate` — video bitrate threshold (kbps) below which files are left untouched.
- `--force-reencode` — force re-encoding even when the codec already matches.

Supported GPUs:
- **AMD (VA-API):** `av1_vaapi` / `hevc_vaapi`
- **NVIDIA (NVENC):** `av1_nvenc` / `hevc_nvenc`
- **Intel (VA-API):** `av1_vaapi` / `hevc_vaapi`
- **CPU fallback:** `libx265`

## Audio Compression

`compress` and `full` default to `--audio-codec opus`. Already compact tracks (`opus` and low-bitrate `aac`/`mp3`) are stream-copied; `5.1(side)` and `7.1(wide)` layouts are normalized automatically for `libopus`.

- `--audio-codec opus` *(default for `compress`/`full`)* — auto bitrate: 64k (mono), 128k (stereo), 224k (5.1), 256k (7.1).
- `--audio-codec aac` — widest browser compatibility (auto bitrate: 160k stereo, 320k 5.1).
- `--audio-codec copy` — keep source audio streams untouched.
- `--audio-bitrate <value>` — explicit bitrate (e.g. `128k` or `192k`).
- `--audio-channels <n>` — downmix (e.g. `2` for stereo).

## Examples

```bash
# Compress video to AV1 and audio to Opus
./bin/operate run Media/TV/SomeShow --mode compress

# Compress video only, keep original audio
./bin/operate run Media/TV/SomeShow --mode compress --audio-codec copy

# Override audio settings when applying an existing plan
./bin/operate apply ./out/plan.json --audio-codec opus --audio-channels 2
```

## Matroska Subtitle Compatibility

Subtitles incompatible with `.mkv` (`mov_text` / `tx3g`, `ttml`, `eia_608`) are converted to `srt` automatically. Native formats (`ass`, `ssa`, `srt`, `webvtt`, `dvd_subtitle`, `hdmv_pgs_subtitle`) are copied unchanged.
