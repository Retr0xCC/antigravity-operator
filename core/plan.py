"""Safe execution engine for Antigravity Media Operator plans (plan.json).

Executes media organization and transcoding plans natively on the host:
- Safe execution using shell=False to prevent command injection from torrent titles.
- Hardlinking with EXDEV cross-filesystem fallback.
- Native host GPU hardware transcoding (VA-API / NVENC / CPU).
- Atomic replacement and size rollback safety.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable


logger = logging.getLogger("antigravity.plan")


class PlanError(Exception):
    """Raised when plan validation or execution fails."""


def _is_same_file(src: Path, dst: Path) -> bool:
    """Return True if src and dst resolve to the same path or underlying inode."""
    try:
        if src.resolve() == dst.resolve():
            return True
    except OSError:
        pass
    try:
        return dst.exists() and os.path.samefile(src, dst)
    except OSError:
        return False


_SUPPORTED_AUDIO_CODECS = ("copy", "opus", "aac")

_AUDIO_FFMPEG_ENCODERS = {
    "opus": "libopus",
    "aac": "aac",
}

_OPUS_DEFAULT_BITRATES = {1: "64k", 2: "128k", 6: "224k", 8: "256k"}
_AAC_DEFAULT_BITRATES = {1: "96k", 2: "160k", 6: "320k", 8: "384k"}


def _default_quality_for_encoder(encoder: str) -> int:
    """Return default quality parameter for an encoder (85 for av1_vaapi, 28 otherwise)."""
    return 85 if encoder == "av1_vaapi" else 28


def _normalize_audio_bitrate(bitrate: str | int | None) -> str | None:
    """Normalize audio bitrate into FFmpeg notation (e.g. 128 -> '128k')."""
    if bitrate is None:
        return None
    val = str(bitrate).strip()
    if not val:
        return None
    return f"{val}k" if val.isdigit() else val


def _default_audio_bitrate(audio_codec: str, channels: int) -> str:
    """Return transparent target bitrate for audio_codec based on channel count."""
    table = _OPUS_DEFAULT_BITRATES if audio_codec == "opus" else _AAC_DEFAULT_BITRATES
    if channels <= 1:
        return table[1]
    if channels <= 2:
        return table[2]
    if channels <= 6:
        return table[6]
    return table[8]


def _normalized_opus_layout(channels: int, layout: str) -> str | None:
    """Return standard channel layout name when source layout needs normalization for libopus.

    libopus rejects surround layouts like '5.1(side)' or '7.1(wide)' under default mapping.
    """
    if channels <= 2:
        return None
    standard_by_channels = {3: "3.0", 4: "4.0", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}
    target_layout = standard_by_channels.get(channels)
    if not target_layout:
        return None
    if not layout or "side" in layout or "wide" in layout or layout != target_layout:
        return target_layout
    return None


_COMPACT_LOSSY_CODECS = ("opus", "aac", "mp3", "vorbis")


def _parse_bitrate_bps(bitrate: str | None) -> int | None:
    """Parse FFmpeg bitrate string (e.g. '128k') into bits per second."""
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


def _extract_stream_bps(stream: dict[str, Any]) -> int | None:
    """Extract audio stream bitrate in bps from ffprobe bit_rate or MKV BPS tags."""
    raw = stream.get("bit_rate")
    if raw is not None and str(raw).isdigit():
        return int(raw)
    tags = stream.get("tags") or {}
    for key, val in tags.items():
        if (key == "BPS" or key.startswith("BPS-")) and str(val).isdigit():
            return int(val)
    return None


_MATROSKA_CONTAINERS = frozenset({".mkv", ".mka"})
_MATROSKA_INCOMPATIBLE_SUBTITLE_CODECS = frozenset({
    "mov_text",
    "tx3g",
    "ttml",
    "eia_608",
    "cea_608",
    "eia_708",
    "cea_708",
})


def _probe_streams(src: Path, stream_type: str, entries: str) -> list[dict[str, Any]]:
    """Inspect streams of a given type in src via ffprobe; returns empty list on fallback."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not src.is_file():
        return []
    cmd = [
        ffprobe,
        "-v", "error",
        "-select_streams", stream_type,
        "-show_entries", entries,
        "-of", "json",
        str(src),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            return []
        return json.loads(res.stdout).get("streams", [])
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError, ValueError):
        return []


def _probe_audio_streams(src: Path) -> list[dict[str, Any]]:
    """Inspect audio streams in src via ffprobe; returns empty list on fallback."""
    return _probe_streams(
        src,
        "a",
        "stream=index,codec_name,channels,channel_layout,bit_rate:stream_tags",
    )


def _probe_subtitle_streams(src: Path) -> list[dict[str, Any]]:
    """Inspect subtitle streams in src via ffprobe; returns empty list on fallback."""
    return _probe_streams(src, "s", "stream=index,codec_name,codec_tag_string")


def probe_media_summary(path: Path) -> dict[str, Any]:
    """Return compact ffprobe summary (duration, stream counts, size) or {} if unavailable."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not path.is_file():
        return {}
    cmd = [
        ffprobe,
        "-v", "error",
        "-show_entries", "format=duration,size:stream=codec_type,codec_name",
        "-of", "json",
        str(path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0 or not res.stdout.strip():
            return {}
        data = json.loads(res.stdout)
        streams = data.get("streams") or []
        fmt = data.get("format") or {}
        raw_dur = fmt.get("duration")
        duration = float(raw_dur) if raw_dur not in (None, "N/A", "") else None
        raw_size = fmt.get("size")
        size = int(raw_size) if raw_size not in (None, "N/A", "") else path.stat().st_size
        return {
            "duration": duration,
            "size": size,
            "video_count": sum(1 for s in streams if s.get("codec_type") == "video"),
            "audio_count": sum(1 for s in streams if s.get("codec_type") == "audio"),
            "subtitle_count": sum(1 for s in streams if s.get("codec_type") == "subtitle"),
            "video_codecs": [s.get("codec_name") for s in streams if s.get("codec_type") == "video"],
            "audio_codecs": [s.get("codec_name") for s in streams if s.get("codec_type") == "audio"],
        }
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError, ValueError):
        return {}


def verify_media_output(src: Path, dst: Path, *, is_sample: bool = False) -> list[str]:
    """Compare source and output media integrity via ffprobe; returns list of errors."""
    if not dst.is_file() or dst.stat().st_size == 0:
        return [f"Output file missing or empty: {dst}"]
    src_info = probe_media_summary(src)
    dst_info = probe_media_summary(dst)
    if not src_info or not dst_info:
        return []
    errors: list[str] = []
    if src_info["video_count"] > 0 and dst_info["video_count"] < src_info["video_count"]:
        errors.append(
            f"Video stream count dropped ({src_info['video_count']} -> {dst_info['video_count']})"
        )
    if src_info["audio_count"] > 0 and dst_info["audio_count"] < src_info["audio_count"]:
        errors.append(
            f"Audio stream count dropped ({src_info['audio_count']} -> {dst_info['audio_count']})"
        )
    if src_info["subtitle_count"] > 0 and dst_info["subtitle_count"] < src_info["subtitle_count"]:
        errors.append(
            f"Subtitle stream count dropped ({src_info['subtitle_count']} -> {dst_info['subtitle_count']})"
        )
    if not is_sample:
        s_dur = src_info.get("duration")
        d_dur = dst_info.get("duration")
        if s_dur and s_dur > 0 and d_dur is not None:
            tol = max(2.0, s_dur * 0.01)
            if abs(d_dur - s_dur) > tol:
                errors.append(
                    f"Duration mismatch ({s_dur:.2f}s -> {d_dur:.2f}s, tolerance ±{tol:.2f}s)"
                )
    return errors


def _backup_existing_dst(dst: Path, trash_dir: Path | None) -> Path | None:
    """Move an existing destination file into trash_dir before overwriting, returning backup path."""
    if not trash_dir or (not dst.exists() and not dst.is_symlink()):
        return None
    trash_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = trash_dir / f"{stamp}_{dst.name}"
    idx = 1
    while backup.exists():
        backup = trash_dir / f"{stamp}_{idx}_{dst.name}"
        idx += 1
    try:
        shutil.move(str(dst), str(backup))
        return backup
    except OSError:
        shutil.copy2(dst, backup)
        dst.unlink()
        return backup


def _replace_dst_safe(tmp_dst: Path, dst: Path, trash_dir: Path | None) -> Path | None:
    """Atomically replace dst with tmp_dst, preserving any previous dst in trash_dir."""
    backup = None
    if dst.exists() or dst.is_symlink():
        if trash_dir is not None:
            backup = _backup_existing_dst(dst, trash_dir)
        else:
            dst.unlink()
    os.replace(tmp_dst, dst)
    return backup


def write_journal(journal_path: Path, entries: list[dict[str, Any]], meta: dict[str, Any] | None = None) -> Path:
    """Atomically persist an execution journal JSON file."""
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        **(meta or {}),
        "entries": entries,
    }
    tmp = journal_path.with_suffix(".journal.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, journal_path)
    return journal_path


def undo_journal(
    journal_path: Path | str,
    dry_run: bool = False,
    progress_cb: Callable[[str], None] | None = None,
) -> bool:
    """Revert mutations recorded in journal.json in reverse order."""
    p = Path(journal_path)
    if not p.is_file():
        raise PlanError(f"Journal file not found: {journal_path}")
    data = json.loads(p.read_text(encoding="utf-8"))
    entries = list(data.get("entries") or [])

    def report(text: str) -> None:
        if progress_cb:
            progress_cb(text)
        else:
            print(text)

    ok_all = True
    prefix = "[SIMULATION] " if dry_run else ""
    report(f"==> {prefix}Undoing {len(entries)} journal entry(ies) from {p}...")

    for entry in reversed(entries):
        op = entry.get("op")
        if op == "mkdir":
            target = Path(entry["path"])
            if entry.get("created") and target.is_dir():
                try:
                    if not any(target.iterdir()):
                        report(f"[RMDIR] {target}")
                        if not dry_run:
                            target.rmdir()
                    else:
                        report(f"[SKIP] Directory not empty: {target}")
                except OSError as e:
                    report(f"[ERROR] Failed to remove dir {target}: {e}")
                    ok_all = False
            continue

        dst = Path(entry["dst"])
        backup_raw = entry.get("backup")
        if backup_raw:
            backup = Path(backup_raw)
            if not backup.exists():
                report(f"[ERROR] Backup missing for restore: {backup} -> {dst}")
                ok_all = False
                continue
            report(f"[RESTORE] {backup.name} -> {dst}")
            if not dry_run:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists() or dst.is_symlink():
                    dst.unlink()
                shutil.move(str(backup), str(dst))
        elif not entry.get("existed_before", False):
            if dst.exists() or dst.is_symlink():
                report(f"[UNLINK] {dst}")
                if not dry_run:
                    dst.unlink()

    report(f"==> {prefix}Undo {'completed' if ok_all else 'completed with errors'}.")
    return ok_all


def _build_subtitle_ffmpeg_args(src: Path, dst: Path | None = None) -> list[str]:
    """Build per-stream FFmpeg subtitle codec args, converting Matroska-incompatible codecs to srt."""
    args: list[str] = ["-c:s", "copy"]
    if dst is not None and dst.suffix.lower() not in _MATROSKA_CONTAINERS:
        return args

    for idx, stream in enumerate(_probe_subtitle_streams(src)):
        codec = str(stream.get("codec_name") or "").lower()
        tag = str(stream.get("codec_tag_string") or "").lower()
        if codec in _MATROSKA_INCOMPATIBLE_SUBTITLE_CODECS or tag in _MATROSKA_INCOMPATIBLE_SUBTITLE_CODECS:
            args.extend([f"-c:s:{idx}", "srt"])
    return args


def _build_audio_ffmpeg_args(
    src: Path,
    audio_codec: str,
    audio_bitrate: str | int | None = None,
    audio_channels: int | None = None,
    force_reencode: bool = False,
) -> list[str]:
    """Build safe per-stream FFmpeg audio encoding arguments."""
    codec = (audio_codec or "opus").lower()
    if codec == "copy" or codec not in _AUDIO_FFMPEG_ENCODERS:
        return ["-c:a", "copy"]

    enc_name = _AUDIO_FFMPEG_ENCODERS[codec]
    norm_br = _normalize_audio_bitrate(audio_bitrate)
    streams = _probe_audio_streams(src)

    if not streams:
        eff_ch = audio_channels if (audio_channels and audio_channels > 0) else 2
        eff_br = norm_br or _default_audio_bitrate(codec, eff_ch)
        args = ["-c:a", enc_name, "-b:a", eff_br]
        if codec == "opus":
            args.extend(["-vbr", "on"])
        if audio_channels and audio_channels > 0:
            args.extend(["-ac", str(audio_channels)])
        return args

    args: list[str] = ["-c:a", "copy"]
    for idx, stream in enumerate(streams):
        src_codec = str(stream.get("codec_name") or "").lower()
        src_ch = int(stream.get("channels") or 2)
        src_layout = str(stream.get("channel_layout") or "").lower()
        downmix = audio_channels is not None and audio_channels > 0 and src_ch > audio_channels
        target_ch = audio_channels if downmix else src_ch

        if target_ch <= 0 or target_ch > 8:
            continue

        eff_br = norm_br or _default_audio_bitrate(codec, target_ch)
        target_bps = _parse_bitrate_bps(eff_br)
        src_bps = _extract_stream_bps(stream)

        if not force_reencode and not downmix:
            if src_codec == codec:
                continue
            if (
                src_codec in _COMPACT_LOSSY_CODECS
                and src_bps is not None
                and target_bps is not None
                and src_bps <= target_bps
            ):
                continue

        args.extend([f"-c:a:{idx}", enc_name, f"-b:a:{idx}", eff_br])
        if codec == "opus":
            args.extend([f"-vbr:a:{idx}", "on"])
        if downmix:
            args.extend([f"-ac:a:{idx}", str(audio_channels)])
        elif codec == "opus":
            norm_layout = _normalized_opus_layout(target_ch, src_layout)
            if norm_layout:
                args.extend([f"-filter:a:{idx}", f"aformat=channel_layouts={norm_layout}"])

    return args


def load_plan(plan_path: Path | str) -> dict[str, Any]:
    """Read and parse plan.json."""
    p = Path(plan_path)
    if not p.is_file():
        raise PlanError(f"Plan file not found: {plan_path}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise PlanError(f"Failed to parse plan JSON: {e}") from e


def validate_plan(data: dict[str, Any]) -> list[str]:
    """Validate plan structure. Returns a list of error strings (empty if valid)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["Plan root must be a JSON object"]

    actions = data.get("actions")
    if not isinstance(actions, list):
        return ["Plan must contain an 'actions' list"]

    for i, act in enumerate(actions):
        if not isinstance(act, dict):
            errors.append(f"Action #{i} must be an object")
            continue
        act_type = act.get("type")
        if act_type not in ("mkdir", "link", "remux", "transcode"):
            errors.append(f"Action #{i} has unsupported type: {act_type}")
            continue

        if act_type == "mkdir":
            if not act.get("path"):
                errors.append(f"Action #{i} (mkdir) missing 'path'")
        elif act_type in ("link", "remux", "transcode"):
            if not act.get("src"):
                errors.append(f"Action #{i} ({act_type}) missing 'src'")
            if not act.get("dst"):
                errors.append(f"Action #{i} ({act_type}) missing 'dst'")
            if act_type == "transcode":
                ac = act.get("audio_codec")
                if ac is not None and str(ac).lower() not in _SUPPORTED_AUDIO_CODECS:
                    errors.append(f"Action #{i} (transcode) has unsupported audio_codec: {ac}")
                ach = act.get("audio_channels")
                if ach is not None and (not isinstance(ach, int) or isinstance(ach, bool) or ach <= 0):
                    errors.append(f"Action #{i} (transcode) has invalid audio_channels: {ach}")
                ss = act.get("sample_seconds")
                if ss is not None and (isinstance(ss, bool) or not isinstance(ss, (int, float)) or ss <= 0):
                    errors.append(f"Action #{i} (transcode) has invalid sample_seconds: {ss}")

    return errors


def execute_action(
    action: dict[str, Any],
    dry_run: bool = False,
    progress_cb: Callable[[str], None] | None = None,
    *,
    trash_dir: Path | None = None,
    journal_entries: list[dict[str, Any]] | None = None,
    verify: bool = True,
) -> bool:
    """Execute a single plan action safely on the host."""
    act_type = action["type"]

    def report(text: str) -> None:
        if progress_cb:
            progress_cb(text)
        else:
            print(text)

    if act_type == "mkdir":
        target = Path(action["path"])
        existed = target.exists()
        report(f"[MKDIR] {target}")
        if not dry_run:
            target.mkdir(parents=True, exist_ok=True)
            if journal_entries is not None and not existed:
                journal_entries.append({"op": "mkdir", "path": str(target), "created": True})
        return True

    src = Path(action["src"])
    dst = Path(action["dst"])

    if not dry_run and not src.exists():
        report(f"[ERROR] Source file missing: {src}")
        return False

    # Ensure parent directory exists
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)

    existed_before = dst.exists() or dst.is_symlink()

    if act_type == "link":
        report(f"[LINK] {src.name} -> {dst}")
        if dry_run:
            return True

        if _is_same_file(src, dst):
            report(f"  [OK] Already linked: {dst.name}")
            return True

        backup = None
        if existed_before:
            backup = _backup_existing_dst(dst, trash_dir) if trash_dir is not None else None
            if backup is None and (dst.exists() or dst.is_symlink()):
                dst.unlink()

        try:
            os.link(src, dst)
        except OSError as e:
            # Cross-device link fallback (different filesystems/partitions)
            if e.errno == 18:  # EXDEV
                report(f"  [WARN] Cross-device link not supported; copying instead: {dst.name}")
                shutil.copy2(src, dst)
            else:
                if backup and backup.exists():
                    shutil.move(str(backup), str(dst))
                report(f"  [ERROR] Link failed: {e}")
                return False
        if journal_entries is not None:
            journal_entries.append({
                "op": "link",
                "src": str(src),
                "dst": str(dst),
                "backup": str(backup) if backup else None,
                "existed_before": existed_before,
            })
        return True

    elif act_type == "remux":
        report(f"[REMUX] {src.name} -> {dst}")
        if dry_run:
            return True

        tmp_dst = dst.with_suffix(".tmp.mkv")
        if tmp_dst.exists():
            tmp_dst.unlink()

        # Build safe mkvmerge or ffmpeg command
        mkvmerge = shutil.which("mkvmerge")
        if mkvmerge:
            cmd = [mkvmerge, "-o", str(tmp_dst), str(src)]
            for audio in action.get("audio", []):
                if os.path.exists(audio):
                    cmd.append(str(audio))
            for sub in action.get("subtitles", []):
                if os.path.exists(sub):
                    cmd.append(str(sub))
        else:
            ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
            subtitle_args = _build_subtitle_ffmpeg_args(src, dst)
            cmd = [
                ffmpeg, "-y", "-i", str(src),
                "-map", "0:v", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?",
                "-c:v", "copy", "-c:a", "copy", *subtitle_args, "-c:t", "copy",
                str(tmp_dst),
            ]

        try:
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
            if res.returncode != 0 or not tmp_dst.is_file() or tmp_dst.stat().st_size == 0:
                raw_err = res.stderr.decode("utf-8", errors="ignore").strip()
                err_msg = raw_err[-600:] if res.returncode != 0 and raw_err else "empty output file"
                report(f"  [ERROR] Remux failed: {err_msg}")
                if tmp_dst.exists():
                    tmp_dst.unlink()
                return False
            if verify:
                v_errs = verify_media_output(src, tmp_dst)
                if v_errs:
                    report("  [ERROR] Remux post-check failed: " + "; ".join(v_errs))
                    if tmp_dst.exists():
                        tmp_dst.unlink()
                    return False
            backup = _replace_dst_safe(tmp_dst, dst, trash_dir)
            if journal_entries is not None:
                journal_entries.append({
                    "op": "remux",
                    "src": str(src),
                    "dst": str(dst),
                    "backup": str(backup) if backup else None,
                    "existed_before": existed_before,
                })
            return True
        except Exception as e:
            report(f"  [ERROR] Remux execution error: {e}")
            if tmp_dst.exists():
                tmp_dst.unlink()
            return False

    elif act_type == "transcode":
        backend = action.get("backend", "vaapi")
        encoder = action.get("encoder", "av1_vaapi")
        video_copy = (encoder == "copy") or (action.get("video_codec") == "copy")
        default_quality = _default_quality_for_encoder(encoder)
        raw_quality = action.get("quality")
        quality = default_quality if raw_quality is None else raw_quality
        audio_codec = str(action.get("audio_codec") or "opus").lower()
        audio_bitrate = action.get("audio_bitrate")
        audio_channels = action.get("audio_channels")
        force_reencode = bool(action.get("force_reencode", False))
        sample_seconds = action.get("sample_seconds")
        is_sample = sample_seconds is not None

        if is_sample and _is_same_file(src, dst):
            report("  [ERROR] Refusing sample_seconds transcode when src == dst")
            return False

        audio_desc = f", audio={audio_codec}" if audio_codec != "copy" else ""
        video_desc = "copy" if video_copy else f"{encoder}, Q={quality}"
        sample_desc = f", sample={sample_seconds}s" if is_sample else ""
        report(f"[TRANSCODE] {src.name} ({video_desc}{audio_desc}{sample_desc}) -> {dst}")
        if dry_run:
            return True

        tmp_dst = dst.with_suffix(".transcoding.tmp.mkv")
        if tmp_dst.exists():
            tmp_dst.unlink()

        ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
        audio_args = _build_audio_ffmpeg_args(
            src=src,
            audio_codec=audio_codec,
            audio_bitrate=audio_bitrate,
            audio_channels=audio_channels,
            force_reencode=force_reencode,
        )
        subtitle_args = _build_subtitle_ffmpeg_args(src, dst)
        cmd: list[str] = [ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "warning"]
        common_maps = ["-map", "0:v", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?", "-c:v", "copy"]
        sample_args = ["-t", str(sample_seconds)] if is_sample else []
        common_tail = [*audio_args, *subtitle_args, "-c:t", "copy", *sample_args, str(tmp_dst)]

        if video_copy:
            cmd.extend(["-i", str(src), *common_maps, *common_tail])
        elif backend == "vaapi":
            device = action.get("device", "/dev/dri/renderD128")
            dev_str = device if (device and os.path.exists(device)) else "/dev/dri/renderD128"
            # Decode in software and upload via pad+format to avoid hwaccel_output_format
            # breaking embedded PNG/MJPEG cover streams (v:1/v:2) or 10-bit/unaligned frames.
            cmd.extend([
                "-vaapi_device", dev_str,
                "-i", str(src),
                *common_maps,
                "-c:v:0", encoder,
                "-filter:v:0", "pad=ceil(iw/16)*16:ceil(ih/2)*2,format=nv12|p010,hwupload",
                "-rc_mode:v:0", "CQP",
                "-global_quality:v:0", str(quality),
                *common_tail,
            ])
        elif backend == "nvenc":
            cmd.extend([
                "-hwaccel", "cuda",
                "-i", str(src),
                *common_maps,
                "-c:v:0", encoder,
                "-cq:v:0", str(quality),
                *common_tail,
            ])
        else:
            # Software fallback
            cmd.extend([
                "-i", str(src),
                *common_maps,
                "-c:v:0", encoder,
                "-crf:v:0", str(quality),
                *common_tail,
            ])

        try:
            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=False)
            if res.returncode != 0 or not tmp_dst.is_file() or tmp_dst.stat().st_size == 0:
                raw_err = res.stderr.decode("utf-8", errors="ignore").strip()
                err_msg = (
                    raw_err[-600:]
                    if res.returncode != 0 and raw_err
                    else "empty output file"
                )
                report(f"  [ERROR] Transcode failed: {err_msg}")
                if tmp_dst.exists():
                    tmp_dst.unlink()
                return False

            if verify:
                v_errs = verify_media_output(src, tmp_dst, is_sample=is_sample)
                if v_errs:
                    report("  [ERROR] Transcode post-check failed: " + "; ".join(v_errs))
                    if tmp_dst.exists():
                        tmp_dst.unlink()
                    return False

            # Size Rollback Safety: check if compressed file is actually smaller
            orig_size = src.stat().st_size
            comp_size = tmp_dst.stat().st_size
            if not is_sample and comp_size >= orig_size and not action.get("force_keep", False):
                report(f"  [ROLLBACK] Transcoded size ({comp_size} B) >= Original ({orig_size} B). Keeping original.")
                tmp_dst.unlink()
                # Preserve dst if it already exists (in-place src == dst or existing hardlink).
                # Only create a hardlink when dst does not exist yet (e.g. fresh Downloads -> Media ingest).
                if not dst.exists() and not dst.is_symlink() and not _is_same_file(src, dst):
                    try:
                        os.link(src, dst)
                    except OSError as e:
                        if e.errno == 18:  # EXDEV
                            shutil.copy2(src, dst)
                        else:
                            raise
                    if journal_entries is not None:
                        journal_entries.append({
                            "op": "link",
                            "src": str(src),
                            "dst": str(dst),
                            "backup": None,
                            "existed_before": False,
                        })
                return True

            # [COMMIT] Verified tmp_dst is non-empty and smaller (or force_keep=True / sample).
            # Backup/unlink dst before os.replace so hardlinked sources keep their original inode intact.
            backup = _replace_dst_safe(tmp_dst, dst, trash_dir)
            if journal_entries is not None:
                journal_entries.append({
                    "op": "transcode",
                    "src": str(src),
                    "dst": str(dst),
                    "backup": str(backup) if backup else None,
                    "existed_before": existed_before,
                    "sample": is_sample,
                })
            if is_sample:
                report(f"  [SAMPLE] {comp_size / (1024 * 1024):.1f} MB written: {dst.name}")
            else:
                saved_mb = (orig_size - comp_size) / (1024 * 1024)
                report(f"  [SAVED] {saved_mb:.1f} MB saved! Committed: {dst.name}")
            return True
        except Exception as e:
            report(f"  [ERROR] Transcode error: {e}")
            if tmp_dst.exists():
                tmp_dst.unlink()
            return False

    return False


def execute_plan(
    plan_path: Path | str,
    dry_run: bool = False,
    progress_cb: Callable[[str], None] | None = None,
    audio_codec: str | None = None,
    audio_bitrate: str | int | None = None,
    audio_channels: int | None = None,
    journal_path: Path | str | None = None,
    trash_dir: Path | str | None = None,
    verify: bool = True,
) -> bool:
    """Execute all actions in plan.json, recording a rollback journal when not dry_run."""
    if audio_codec is not None and audio_codec.lower() not in _SUPPORTED_AUDIO_CODECS:
        raise PlanError(f"Unsupported audio_codec override: {audio_codec}")
    if audio_channels is not None and audio_channels <= 0:
        raise PlanError(f"Invalid audio_channels override: {audio_channels}")

    p_path = Path(plan_path)
    data = load_plan(p_path)
    errs = validate_plan(data)
    if errs:
        raise PlanError(f"Invalid plan format:\n" + "\n".join(f"- {e}" for e in errs))

    actions = data.get("actions", [])
    total = len(actions)
    success_count = 0
    journal_entries: list[dict[str, Any]] | None = None if dry_run else []
    eff_journal: Path | None = None
    eff_trash: Path | None = None
    if not dry_run:
        run_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        eff_journal = Path(journal_path) if journal_path else (p_path.parent / "journal.json")
        eff_trash = Path(trash_dir) if trash_dir else (eff_journal.parent / ".trash" / run_stamp)

    prefix = "[SIMULATION] " if dry_run else ""
    if progress_cb:
        progress_cb(f"==> {prefix}Executing plan with {total} action(s)...")
    else:
        print(f"==> {prefix}Executing plan with {total} action(s)...")

    for i, act in enumerate(actions, 1):
        eff_act = act
        if act.get("type") == "transcode" and (
            audio_codec is not None or audio_bitrate is not None or audio_channels is not None
        ):
            eff_act = dict(act)
            if audio_codec is not None:
                eff_act["audio_codec"] = audio_codec.lower()
            if audio_bitrate is not None:
                eff_act["audio_bitrate"] = audio_bitrate
            if audio_channels is not None:
                eff_act["audio_channels"] = audio_channels
        if execute_action(
            eff_act,
            dry_run=dry_run,
            progress_cb=progress_cb,
            trash_dir=eff_trash,
            journal_entries=journal_entries,
            verify=verify,
        ):
            success_count += 1

    if eff_journal is not None and journal_entries is not None and journal_entries:
        write_journal(
            eff_journal,
            journal_entries,
            meta={"plan_file": str(p_path.resolve()), "succeeded": success_count, "total": total},
        )
        j_msg = f"==> Journal saved: {eff_journal} (undo with: bin/operate undo {eff_journal})"
        if progress_cb:
            progress_cb(j_msg)
        else:
            print(j_msg)

    summary = f"\n==> {prefix}Finished: {success_count}/{total} action(s) successful."
    if progress_cb:
        progress_cb(summary)
    else:
        print(summary)

    return success_count == total
