"""Multi-backend video compression engine supporting AMD VA-API, NVIDIA NVENC, and CPU.

Features:
- AMD Radeon RX 7000 / RDNA 3 AV1 & HEVC hardware compression via VA-API.
- NVIDIA NVENC HEVC & AV1 compression via CUDA.
- CPU fallback (SVT-AV1, x265).
- Atomic commit with TempFileGuard and rollback protection.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .cleanup import TempFileGuard
from .models import EncoderSettings
from .probe import (
    get_audio_streams,
    get_subtitle_streams,
    get_video_codec,
    has_compressible_audio,
    is_already_encoded,
    is_audio_stream_already_compact,
    parse_bitrate_bps,
    probe_file,
)


_AUDIO_ENCODERS = {"opus": "libopus", "aac": "aac"}
_OPUS_DEFAULT_BITRATES = {1: "64k", 2: "128k", 6: "224k", 8: "256k"}
_AAC_DEFAULT_BITRATES = {1: "96k", 2: "160k", 6: "320k", 8: "384k"}
_MATROSKA_INCOMPATIBLE_SUBTITLES = frozenset({
    "mov_text",
    "tx3g",
    "ttml",
    "eia_608",
    "cea_608",
    "eia_708",
    "cea_708",
})


def _default_audio_bitrate(audio_codec: str, channels: int) -> str:
    """Return transparent target bitrate based on audio codec and channel count."""
    table = _OPUS_DEFAULT_BITRATES if audio_codec == "opus" else _AAC_DEFAULT_BITRATES
    if channels <= 1:
        return table[1]
    if channels <= 2:
        return table[2]
    if channels <= 6:
        return table[6]
    return table[8]


def _normalized_opus_layout(channels: int, layout: str) -> str | None:
    """Return standard layout when libopus requires normalization (e.g. '5.1(side)' -> '5.1')."""
    if channels <= 2:
        return None
    standard = {3: "3.0", 4: "4.0", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}.get(channels)
    if not standard:
        return None
    if not layout or "side" in layout or "wide" in layout or layout != standard:
        return standard
    return None


def build_audio_args(
    input_file: Path,
    settings: EncoderSettings,
    probe_data: dict | None = None,
) -> list[str]:
    """Build per-stream FFmpeg audio arguments for copy, opus, or aac."""
    codec = (settings.audio_codec or "copy").lower()
    if codec == "copy" or codec not in _AUDIO_ENCODERS:
        return ["-c:a", "copy"]

    enc_name = _AUDIO_ENCODERS[codec]
    streams = get_audio_streams(input_file, probe_data=probe_data) if input_file.is_file() else []
    target_ch_opt = settings.audio_channels if (settings.audio_channels and settings.audio_channels > 0) else None

    if not streams:
        eff_ch = target_ch_opt or 2
        eff_br = settings.audio_bitrate or _default_audio_bitrate(codec, eff_ch)
        args = ["-c:a", enc_name, "-b:a", eff_br]
        if codec == "opus":
            args.extend(["-vbr", "on"])
        if target_ch_opt:
            args.extend(["-ac", str(target_ch_opt)])
        return args

    args: list[str] = ["-c:a", "copy"]
    for idx, stream in enumerate(streams):
        src_ch = int(stream.get("channels") or 2)
        src_layout = str(stream.get("channel_layout") or "").lower()
        downmix = target_ch_opt is not None and src_ch > target_ch_opt
        eff_ch = target_ch_opt if downmix else src_ch

        if eff_ch <= 0 or eff_ch > 8:
            continue
        eff_br = settings.audio_bitrate or _default_audio_bitrate(codec, eff_ch)
        if is_audio_stream_already_compact(
            stream,
            target_codec=codec,
            target_bitrate_bps=parse_bitrate_bps(eff_br),
            target_channels=target_ch_opt,
            force_reencode=settings.force_reencode,
        ):
            continue

        args.extend([f"-c:a:{idx}", enc_name, f"-b:a:{idx}", eff_br])
        if codec == "opus":
            args.extend([f"-vbr:a:{idx}", "on"])
        if downmix and target_ch_opt:
            args.extend([f"-ac:a:{idx}", str(target_ch_opt)])
        elif codec == "opus":
            norm_layout = _normalized_opus_layout(eff_ch, src_layout)
            if norm_layout:
                args.extend([f"-filter:a:{idx}", f"aformat=channel_layouts={norm_layout}"])

    return args


def build_subtitle_args(
    input_file: Path,
    probe_data: dict | None = None,
) -> list[str]:
    """Build per-stream FFmpeg subtitle arguments, converting Matroska-incompatible codecs to srt."""
    args: list[str] = ["-c:s", "copy"]
    for idx, stream in enumerate(get_subtitle_streams(input_file, probe_data=probe_data)):
        codec = str(stream.get("codec_name") or "").lower()
        tag = str(stream.get("codec_tag_string") or "").lower()
        if codec in _MATROSKA_INCOMPATIBLE_SUBTITLES or tag in _MATROSKA_INCOMPATIBLE_SUBTITLES:
            args.extend([f"-c:s:{idx}", "srt"])
    return args


def get_default_render_device() -> str:
    """Find the default DRI render node."""
    env_dev = os.environ.get("OPERATE_DRI_DEVICE")
    if env_dev and os.path.exists(env_dev):
        return env_dev

    dri_dir = Path("/dev/dri")
    if dri_dir.is_dir():
        render_nodes = sorted(dri_dir.glob("renderD*"))
        if render_nodes:
            return str(render_nodes[0])
    return "/dev/dri/renderD128"


def _build_base_ffmpeg_cmd(
    input_file: Path,
    settings: EncoderSettings,
    pre_input_args: list[str] | None = None,
) -> list[str]:
    """Build common FFmpeg prefix with stream maps, audio args, and Matroska subtitle args."""
    audio_args = build_audio_args(input_file, settings)
    subtitle_args = build_subtitle_args(input_file)
    return [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-loglevel", "warning",
        "-stats",
        *(pre_input_args or []),
        "-i", str(input_file),
        "-map", "0:v",
        "-map", "0:a?",
        "-map", "0:s?",
        "-map", "0:t?",
        "-c:v", "copy",
        "-c:t", "copy",
        *subtitle_args,
        *audio_args,
    ]


def build_vaapi_command(
    input_file: Path,
    temp_output: Path,
    settings: EncoderSettings,
) -> list[str]:
    """Build FFmpeg command for VA-API (AMD Radeon / Intel).

    Optimized for AMD Radeon RX 7000 Series (AV1 & HEVC 10-bit).
    """
    device = settings.device or get_default_render_device()
    codec = settings.codec.lower()

    if codec == "av1":
        enc_name = "av1_vaapi"
    elif codec in ("hevc", "h265"):
        enc_name = "hevc_vaapi"
    else:
        enc_name = "h264_vaapi"

    cmd = _build_base_ffmpeg_cmd(input_file, settings, ["-vaapi_device", device])
    cmd.extend([
        "-c:v:0", enc_name,
        "-filter:v:0", "pad=ceil(iw/16)*16:ceil(ih/2)*2,format=nv12|p010,hwupload",
        "-rc_mode:v:0", "CQP",
        "-global_quality:v:0", str(settings.quality),
        str(temp_output),
    ])
    return cmd


def build_nvenc_command(
    input_file: Path,
    temp_output: Path,
    settings: EncoderSettings,
) -> list[str]:
    """Build FFmpeg command for NVIDIA NVENC HEVC/AV1 10-bit compression."""
    codec = settings.codec.lower()
    enc_name = "av1_nvenc" if codec == "av1" else "hevc_nvenc"

    cmd = _build_base_ffmpeg_cmd(input_file, settings, ["-hwaccel", "cuda"])
    cmd.extend([
        "-c:v:0", enc_name,
        "-profile:v:0", "main10",
        "-pix_fmt:v:0", "p010le",
        "-preset:v:0", settings.preset,
        "-rc:v:0", "constqp",
        "-qp:v:0", str(settings.quality),
    ])

    if settings.gpu is not None and str(settings.gpu) != "0":
        cmd.extend(["-gpu", str(settings.gpu)])

    cmd.append(str(temp_output))
    return cmd


def build_software_command(
    input_file: Path,
    temp_output: Path,
    settings: EncoderSettings,
) -> list[str]:
    """Build FFmpeg command for CPU software compression (SVT-AV1 / x265)."""
    codec = settings.codec.lower()

    if codec == "av1":
        enc_name = "libsvtav1"
        quality_args = ["-crf:v:0", str(settings.quality), "-preset:v:0", "6", "-pix_fmt:v:0", "yuv420p10le"]
    elif codec in ("hevc", "h265"):
        enc_name = "libx265"
        quality_args = ["-crf:v:0", str(settings.quality), "-preset:v:0", "medium", "-pix_fmt:v:0", "yuv420p10le"]
    else:
        enc_name = "libx264"
        quality_args = ["-crf:v:0", str(settings.quality), "-preset:v:0", "medium"]

    cmd = _build_base_ffmpeg_cmd(input_file, settings)
    cmd.extend(["-c:v:0", enc_name, *quality_args, str(temp_output)])
    return cmd


def build_video_copy_command(
    input_file: Path,
    temp_output: Path,
    settings: EncoderSettings,
) -> list[str]:
    """Build FFmpeg command that copies video and compresses audio only."""
    cmd = _build_base_ffmpeg_cmd(input_file, settings)
    cmd.append(str(temp_output))
    return cmd


def build_encode_command(
    input_file: Path,
    temp_output: Path,
    settings: EncoderSettings,
    video_copy: bool = False,
) -> list[str]:
    """Dispatch and construct the appropriate FFmpeg command based on backend."""
    if video_copy:
        return build_video_copy_command(input_file, temp_output, settings)
    backend = (settings.backend or "vaapi").lower()
    if backend == "nvenc":
        return build_nvenc_command(input_file, temp_output, settings)
    elif backend in ("software", "cpu"):
        return build_software_command(input_file, temp_output, settings)
    else:
        return build_vaapi_command(input_file, temp_output, settings)


def compress_video(
    target_file: Path,
    settings: EncoderSettings,
    dry_run: bool = False,
    verbose: bool = False,
) -> tuple[bool, str]:
    """Compress target_file using the configured hardware or software encoder.

    Returns:
        (success, message)
    """
    video_copy = False
    if target_file.is_file():
        probe_data = probe_file(target_file)
        video_ok = not settings.force_reencode and is_already_encoded(
            target_file, target_codec=settings.codec, probe_data=probe_data
        )
        audio_needs_encode = has_compressible_audio(
            target_file,
            target_codec=settings.audio_codec,
            target_channels=settings.audio_channels,
            force_reencode=settings.force_reencode,
            probe_data=probe_data,
            target_bitrate=settings.audio_bitrate,
        )
        if video_ok:
            if not audio_needs_encode:
                current_codec = get_video_codec(target_file, probe_data=probe_data) or "target codec"
                return True, f"SKIPPED: Already encoded in {current_codec.upper()}"
            video_copy = True
    elif not dry_run:
        return False, f"File not found: {target_file}"

    temp_output = target_file.with_name(f"{target_file.stem}.temp.mkv")

    cmd = build_encode_command(target_file, temp_output, settings, video_copy=video_copy)

    if dry_run:
        if verbose:
            v_tag = "COPY" if video_copy else settings.codec.upper()
            a_tag = f" + AUDIO:{settings.audio_codec.upper()}" if settings.audio_codec != "copy" else ""
            print(f"[DRY-RUN] Compress command ({settings.backend.upper()} - {v_tag}{a_tag}) for {target_file.name}:")
            print("  " + " ".join(f'"{arg}"' if " " in arg else arg for arg in cmd))
        return True, "DRY-RUN: Command simulated"

    with TempFileGuard(temp_output) as guard:
        try:
            if verbose:
                v_tag = "COPY" if video_copy else settings.codec.upper()
                a_tag = f" + AUDIO:{settings.audio_codec.upper()}" if settings.audio_codec != "copy" else ""
                print(f">>> Running {settings.backend.upper()} {v_tag}{a_tag} compression:")
                print("  " + " ".join(f'"{arg}"' if " " in arg else arg for arg in cmd))

            orig_size = target_file.stat().st_size

            res = subprocess.run(
                cmd,
                stdout=None if verbose else subprocess.DEVNULL,
                stderr=None,  # let FFmpeg print -stats to stderr
                check=False,
            )

            if res.returncode != 0 or not temp_output.is_file() or temp_output.stat().st_size == 0:
                return False, f"ERROR: {settings.backend.upper()} encoding failed with exit code {res.returncode}"

            new_size = temp_output.stat().st_size
            saved_bytes = orig_size - new_size

            if saved_bytes > 0:
                saved_mb = saved_bytes / (1024 * 1024)
                pct = (saved_bytes / orig_size) * 100
                # Atomic file replacement
                os.replace(temp_output, target_file)
                guard.commit()
                return True, f"SUCCESS: Saved {saved_mb:.2f} MB ({pct:.1f}%) via {settings.codec.upper()}"
            else:
                extra_mb = abs(saved_bytes) / (1024 * 1024)
                # Rollback - guard will delete temp_output on exit
                return False, f"ROLLBACK: Compressed file was {extra_mb:.2f} MB larger than original. Kept original."

        except (subprocess.SubprocessError, OSError) as e:
            return False, f"ERROR: Compression aborted due to exception: {e}"
