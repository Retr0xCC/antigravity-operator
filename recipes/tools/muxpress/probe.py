"""Media probing utilities using ffprobe."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path


def check_ffmpeg_tools() -> tuple[bool, str | None]:
    """Check if ffmpeg and ffprobe are installed and available in PATH."""
    missing = []
    if not shutil.which("ffmpeg"):
        missing.append("ffmpeg")
    if not shutil.which("ffprobe"):
        missing.append("ffprobe")

    if missing:
        return False, f"Required tool(s) not found in system PATH: {', '.join(missing)}"
    return True, None


def probe_file(filepath: Path) -> dict:
    """Run ffprobe on a file and return parsed JSON metadata.

    Returns empty dict if ffprobe fails or file cannot be probed.
    """
    if not filepath.is_file():
        return {}

    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_streams",
        "-show_format",
        "-of", "json",
        str(filepath),
    ]

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            return {}
        return json.loads(res.stdout)
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        return {}


def get_video_codec(filepath: Path, probe_data: dict | None = None) -> str | None:
    """Get the codec_name of the first video stream in the file (e.g. 'av1', 'hevc', 'h264')."""
    data = probe_data if probe_data is not None else probe_file(filepath)
    streams = data.get("streams", [])

    for stream in streams:
        if stream.get("codec_type") == "video":
            return stream.get("codec_name", "").lower() or None

    return None


def is_hevc(filepath: Path, probe_data: dict | None = None) -> bool:
    """Check if the first video stream in the file is already encoded in HEVC (H.265)."""
    codec = get_video_codec(filepath, probe_data)
    return codec in {"hevc", "h265"}


def is_av1(filepath: Path, probe_data: dict | None = None) -> bool:
    """Check if the first video stream in the file is already encoded in AV1."""
    codec = get_video_codec(filepath, probe_data)
    return codec == "av1"


def is_already_encoded(filepath: Path, target_codec: str = "hevc", probe_data: dict | None = None) -> bool:
    """Check if file is already encoded in target_codec or a more advanced codec."""
    codec = get_video_codec(filepath, probe_data)
    if not codec:
        return False
    if target_codec == "av1":
        return codec == "av1"
    if target_codec in {"hevc", "h265"}:
        return codec in {"hevc", "h265", "av1"}
    return codec == target_codec


def get_audio_streams(filepath: Path, probe_data: dict | None = None) -> list[dict]:
    """Return list of audio stream dicts from ffprobe metadata."""
    data = probe_data if probe_data is not None else probe_file(filepath)
    return [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]


def get_subtitle_streams(filepath: Path, probe_data: dict | None = None) -> list[dict]:
    """Return list of subtitle stream dicts from ffprobe metadata."""
    data = probe_data if probe_data is not None else probe_file(filepath)
    return [s for s in data.get("streams", []) if s.get("codec_type") == "subtitle"]


_COMPACT_LOSSY_CODECS = ("opus", "aac", "mp3", "vorbis")
_DEFAULT_AUDIO_BITRATES_BPS = {
    "opus": {1: 64_000, 2: 128_000, 6: 224_000, 8: 256_000},
    "aac": {1: 96_000, 2: 160_000, 6: 320_000, 8: 384_000},
}


def extract_audio_stream_bps(stream: dict) -> int | None:
    """Extract audio stream bitrate in bps from ffprobe bit_rate or MKV BPS tags."""
    raw = stream.get("bit_rate")
    if raw is not None and str(raw).isdigit():
        return int(raw)
    tags = stream.get("tags") or {}
    for key, val in tags.items():
        if (key == "BPS" or key.startswith("BPS-")) and str(val).isdigit():
            return int(val)
    return None


def parse_bitrate_bps(bitrate: str | None) -> int | None:
    """Parse bitrate string like '128k' into bits per second."""
    if not bitrate:
        return None
    val = str(bitrate).strip().lower()
    try:
        if val.endswith("k"):
            return int(float(val[:-1]) * 1000)
        if val.endswith("m"):
            return int(float(val[:-1]) * 1_000_000)
        return int(val)
    except ValueError:
        return None


def is_audio_stream_already_compact(
    stream: dict,
    target_codec: str,
    target_bitrate_bps: int | None = None,
    target_channels: int | None = None,
    force_reencode: bool = False,
) -> bool:
    """Return True if an audio stream should be copied instead of re-encoded."""
    if force_reencode:
        return False
    src_codec = str(stream.get("codec_name") or "").lower()
    src_ch = int(stream.get("channels") or 2)
    downmix = target_channels is not None and target_channels > 0 and src_ch > target_channels
    if downmix:
        return False
    if src_codec == target_codec:
        return True
    if src_codec in _COMPACT_LOSSY_CODECS:
        src_bps = extract_audio_stream_bps(stream)
        if src_bps is not None and target_bitrate_bps is not None and src_bps <= target_bitrate_bps:
            return True
    return False


def has_compressible_audio(
    filepath: Path,
    target_codec: str,
    target_channels: int | None = None,
    force_reencode: bool = False,
    probe_data: dict | None = None,
    target_bitrate: str | None = None,
) -> bool:
    """Return True if file has at least one audio stream needing re-encoding."""
    codec = (target_codec or "copy").lower()
    if codec == "copy":
        return False
    streams = get_audio_streams(filepath, probe_data=probe_data)
    br_table = _DEFAULT_AUDIO_BITRATES_BPS.get(codec, _DEFAULT_AUDIO_BITRATES_BPS["opus"])
    explicit_bps = parse_bitrate_bps(target_bitrate)
    for stream in streams:
        src_ch = int(stream.get("channels") or 2)
        downmix = target_channels is not None and target_channels > 0 and src_ch > target_channels
        eff_ch = target_channels if downmix else src_ch
        if not (0 < eff_ch <= 8):
            continue
        ch_bucket = 1 if eff_ch <= 1 else (2 if eff_ch <= 2 else (6 if eff_ch <= 6 else 8))
        eff_bps = explicit_bps or br_table[ch_bucket]
        if not is_audio_stream_already_compact(
            stream,
            target_codec=codec,
            target_bitrate_bps=eff_bps,
            target_channels=target_channels,
            force_reencode=force_reencode,
        ):
            return True
    return False


def get_first_audio_title(filepath: Path, probe_data: dict | None = None) -> str | None:
    """Get the title or language of the first audio stream in the file if present."""
    data = probe_data if probe_data is not None else probe_file(filepath)
    streams = data.get("streams", [])

    for stream in streams:
        if stream.get("codec_type") == "audio":
            tags = stream.get("tags", {})
            return tags.get("title") or tags.get("language")

    return None
