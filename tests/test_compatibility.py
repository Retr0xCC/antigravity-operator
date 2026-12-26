"""Host compatibility and plan engine test suite for Antigravity Media Operator."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.cli import cmd_doctor
from core.gpu import GPUInfo, detect_gpu
from core.launcher import build_host_profile, resolve_default_dest, resolve_kit_path
from core.plan import execute_action, execute_plan, load_plan, validate_plan, PlanError


class TestHostCompatibility(unittest.TestCase):
    """Test suite verifying host environment readiness, kit resolution, and plan safety."""

    def test_gpu_detection(self):
        """Verify hardware/GPU discovery runs without errors on host."""
        gpu = detect_gpu()
        self.assertIsNotNone(gpu)
        self.assertIn(gpu.backend, ("vaapi", "nvenc", "software"))
        self.assertIn(gpu.recommended_codec, ("av1", "hevc"))
        d = gpu.to_dict()
        self.assertIsInstance(d, dict)
        self.assertIn("supports_av1", d)
        self.assertIn("recommended_encoder", d)

    def test_host_profile_generation(self):
        """Verify host_profile.json context is properly generated."""
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "Downloads" / "TestSeries"
            dst = Path(tmpdir) / "Media" / "TV"
            src.mkdir(parents=True)
            dst.mkdir(parents=True)

            profile = build_host_profile(
                source_dir=src,
                dest_dir=dst,
                mode="compress",
                quality=26,
            )

            self.assertEqual(profile["host_input_path"], str(src.resolve()))
            self.assertEqual(profile["host_output_path"], str(dst.resolve()))
            self.assertEqual(profile["mode"], "compress")
            self.assertEqual(profile["quality"], 26)
            self.assertIn("gpu", profile)
            self.assertIn("backend", profile["gpu"])

    def test_plan_validation_and_dry_run(self):
        """Verify plan validation and safe simulation of actions."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            src_file = tmp_path / "ep01.mkv"
            src_file.write_text("dummy media content")
            target_dir = tmp_path / "TV" / "Show (2024)" / "Season 01"
            dst_file = target_dir / "Show S01E01.mkv"

            plan_data = {
                "version": "1.0",
                "category": "tv",
                "title": "Show",
                "year": 2024,
                "actions": [
                    {"type": "mkdir", "path": str(target_dir)},
                    {"type": "link", "src": str(src_file), "dst": str(dst_file)},
                ],
            }

            errors = validate_plan(plan_data)
            self.assertEqual(errors, [])

            plan_file = tmp_path / "plan.json"
            plan_file.write_text(json.dumps(plan_data))

            # Dry-run execution must succeed and NOT create destination files
            ok = execute_plan(plan_file, dry_run=True)
            self.assertTrue(ok)
            self.assertFalse(dst_file.exists())

            # Real execution must create hardlink
            ok_real = execute_plan(plan_file, dry_run=False)
            self.assertTrue(ok_real)
            self.assertTrue(dst_file.exists())
            self.assertEqual(src_file.stat().st_ino, dst_file.stat().st_ino)

    def test_plan_validation_rejects_malformed_actions(self):
        """Verify invalid action types or missing paths are caught by validator."""
        invalid_data = {
            "version": "1.0",
            "actions": [
                {"type": "invalid_action"},
                {"type": "link", "src": "/path/to/src"},  # missing dst
            ],
        }
        errs = validate_plan(invalid_data)
        self.assertGreaterEqual(len(errs), 2)

    def test_kit_resolution_and_spec(self):
        """Verify media-operator kit resolves to the remote GHCR OCI reference."""
        self.assertEqual(resolve_kit_path(), "ghcr.io/retr0xcc/media-operator-kit:latest")

        # Verify operator master AGENTS.md
        master_agents = Path(__file__).resolve().parent.parent / "core" / "AGENTS.md"
        self.assertTrue(master_agents.is_file(), "core/AGENTS.md must exist in operator repo")
        content = master_agents.read_text(encoding="utf-8")
        self.assertIn("IMDb", content)
        self.assertIn("site:imdb.com", content)

    def test_resolve_default_dest_downloads_to_media(self):
        """When --dest is omitted for a path inside Downloads, target sibling Media."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            dl_show = root / "Downloads" / "Torrents" / "SomeShow"
            dl_show.mkdir(parents=True)

            # Even before Media exists, resolve_default_dest must target sibling Media
            self.assertEqual(resolve_default_dest(dl_show), (root / "Media").resolve())

            # When lowercase media exists (and Media does not), reuse existing media
            lowercase_media = root / "media"
            lowercase_media.mkdir()
            self.assertEqual(resolve_default_dest(dl_show), lowercase_media.resolve())

            # For paths outside Downloads (e.g. Media/TV/Show), fall back to src.parent
            media_tv = root / "media" / "TV"
            media_show = media_tv / "SomeShow (2024)"
            media_show.mkdir(parents=True)
            self.assertEqual(resolve_default_dest(media_show), media_tv.resolve())

    def test_build_host_profile_av1_vaapi_default_quality(self):
        """Default quality should be 85 for av1_vaapi and 28 for other encoders."""
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "Downloads" / "Show"
            src.mkdir(parents=True)

            av1_gpu = GPUInfo(
                vendor="amd",
                name="AMD Radeon RX 7800 XT",
                device_path="/dev/dri/renderD128",
                supported_codecs=["av1", "hevc", "h264"],
                recommended_codec="av1",
                recommended_encoder="av1_vaapi",
                backend="vaapi",
                is_hardware=True,
            )
            with patch("core.launcher.detect_gpu", return_value=av1_gpu):
                profile = build_host_profile(source_dir=src)
                self.assertEqual(profile["quality"], 85)
                self.assertEqual(profile["host_output_path"], str((Path(tmpdir) / "Media").resolve()))

            hevc_gpu = GPUInfo(
                vendor="nvidia",
                name="NVIDIA RTX 3080",
                supported_codecs=["hevc", "h264"],
                recommended_codec="hevc",
                recommended_encoder="hevc_nvenc",
                backend="nvenc",
                is_hardware=True,
            )
            with patch("core.launcher.detect_gpu", return_value=hevc_gpu):
                profile = build_host_profile(source_dir=src)
                self.assertEqual(profile["quality"], 28)

    def test_transcode_inplace_rollback_preserves_original(self):
        """In-place transcode rollback (src == dst, new >= orig) must NOT delete original."""
        with tempfile.TemporaryDirectory() as tmpdir:
            media_file = Path(tmpdir) / "Show S01E01.mkv"
            original_bytes = b"ORIGINAL_DATA_" * 100
            media_file.write_bytes(original_bytes)
            orig_ino = media_file.stat().st_ino

            captured_cmds = []

            def fake_run(cmd, **kwargs):
                if "ffprobe" in str(cmd[0]):
                    return subprocess.CompletedProcess(cmd, 0, '{"streams":[]}', "")
                captured_cmds.append(cmd)
                tmp_out = Path(cmd[-1])
                # Write a larger output file to trigger [ROLLBACK]
                tmp_out.write_bytes(b"BLOATED_OUTPUT_" * 200)
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch("core.plan.subprocess.run", side_effect=fake_run):
                ok = execute_action({
                    "type": "transcode",
                    "src": str(media_file),
                    "dst": str(media_file),
                    "backend": "vaapi",
                    "encoder": "av1_vaapi",
                })

            self.assertTrue(ok)
            self.assertTrue(media_file.exists(), "Original file must survive rollback!")
            self.assertEqual(media_file.read_bytes(), original_bytes)
            self.assertEqual(media_file.stat().st_ino, orig_ino)
            self.assertFalse(media_file.with_suffix(".transcoding.tmp.mkv").exists())
            # Verify av1_vaapi uses -rc_mode CQP -global_quality 85, -hide_banner,
            # pad+format=nv12|p010,hwupload, and does NOT force global -hwaccel_output_format vaapi.
            self.assertIn("-hide_banner", captured_cmds[0])
            self.assertIn("-vaapi_device", captured_cmds[0])
            self.assertNotIn("-hwaccel_output_format", captured_cmds[0])
            self.assertIn("-filter:v:0", captured_cmds[0])
            vf_idx = captured_cmds[0].index("-filter:v:0")
            self.assertIn("pad=ceil(iw/16)*16:ceil(ih/2)*2", captured_cmds[0][vf_idx + 1])
            self.assertIn("format=nv12|p010,hwupload", captured_cmds[0][vf_idx + 1])
            self.assertIn("-rc_mode:v:0", captured_cmds[0])
            self.assertIn("-global_quality:v:0", captured_cmds[0])
            gq_idx = captured_cmds[0].index("-global_quality:v:0")
            self.assertEqual(captured_cmds[0][gq_idx + 1], "85")
            self.assertIn("-vbr", captured_cmds[0])

    def test_transcode_error_reports_stderr_tail_instead_of_banner(self):
        """FFmpeg failure must report the tail error message rather than a truncated banner."""
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "ep.mkv"
            dst = Path(tmpdir) / "ep.mkv"
            src.write_bytes(b"DATA" * 20)
            logs = []

            long_banner = "ffmpeg version n9.1 " + ("--enable-foo " * 30)
            actual_err = "\n[av1_vaapi @ 0x1] Actual failure reason here"

            def fake_run(cmd, **kwargs):
                return subprocess.CompletedProcess(
                    cmd, 1, b"", (long_banner + actual_err).encode("utf-8")
                )

            with patch("core.plan.subprocess.run", side_effect=fake_run):
                ok = execute_action(
                    {"type": "transcode", "src": str(src), "dst": str(dst)},
                    progress_cb=logs.append,
                )

            self.assertFalse(ok)
            err_lines = [line for line in logs if "[ERROR]" in line]
            self.assertEqual(len(err_lines), 1)
            self.assertIn("Actual failure reason here", err_lines[0])

    def test_transcode_hardlink_rollback_and_commit(self):
        """Hardlinked transcode preserves hardlink on rollback and breaks inode on commit."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src = root / "Downloads" / "ep01.mkv"
            dst = root / "Media" / "Show S01E01.mkv"
            src.parent.mkdir(parents=True)
            dst.parent.mkdir(parents=True)

            orig_bytes = b"ORIGINAL_VIDEO_" * 100
            src.write_bytes(orig_bytes)
            os.link(src, dst)
            orig_ino = src.stat().st_ino
            self.assertEqual(dst.stat().st_ino, orig_ino)

            # 1. Rollback: bloated output keeps existing hardlink intact
            def fake_run_bloated(cmd, **kwargs):
                if "ffprobe" in str(cmd[0]):
                    return subprocess.CompletedProcess(cmd, 0, '{"streams":[]}', "")
                Path(cmd[-1]).write_bytes(b"LARGER_" * 400)
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch("core.plan.subprocess.run", side_effect=fake_run_bloated):
                ok = execute_action({
                    "type": "transcode",
                    "src": str(src),
                    "dst": str(dst),
                    "backend": "vaapi",
                    "encoder": "av1_vaapi",
                    "quality": 85,
                })

            self.assertTrue(ok)
            self.assertTrue(src.exists() and dst.exists())
            self.assertEqual(dst.stat().st_ino, orig_ino)
            self.assertEqual(dst.read_bytes(), orig_bytes)

            # 2. Commit: smaller output unlinks dst first and keeps src inode untouched
            small_bytes = b"COMPRESSED_AV1"
            def fake_run_smaller(cmd, **kwargs):
                if "ffprobe" in str(cmd[0]):
                    return subprocess.CompletedProcess(cmd, 0, '{"streams":[]}', "")
                Path(cmd[-1]).write_bytes(small_bytes)
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch("core.plan.subprocess.run", side_effect=fake_run_smaller):
                ok = execute_action({
                    "type": "transcode",
                    "src": str(src),
                    "dst": str(dst),
                    "backend": "vaapi",
                    "encoder": "av1_vaapi",
                    "quality": 85,
                })

            self.assertTrue(ok)
            self.assertEqual(src.read_bytes(), orig_bytes)
            self.assertEqual(src.stat().st_ino, orig_ino)
            self.assertEqual(dst.read_bytes(), small_bytes)
            self.assertNotEqual(dst.stat().st_ino, orig_ino)

    def test_transcode_ingest_rollback_and_empty_output(self):
        """Fresh ingest rollback creates hardlink; empty ffmpeg output fails without touching dst."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src = root / "Downloads" / "ep02.mkv"
            dst = root / "Media" / "Show S01E02.mkv"
            src.parent.mkdir(parents=True)
            dst.parent.mkdir(parents=True)
            orig_bytes = b"SOURCE_BYTES_" * 50
            src.write_bytes(orig_bytes)

            def fake_run_empty(cmd, **kwargs):
                if "ffprobe" in str(cmd[0]):
                    return subprocess.CompletedProcess(cmd, 0, '{"streams":[]}', "")
                Path(cmd[-1]).write_bytes(b"")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch("core.plan.subprocess.run", side_effect=fake_run_empty):
                ok_empty = execute_action({
                    "type": "transcode",
                    "src": str(src),
                    "dst": str(src),
                    "backend": "vaapi",
                    "encoder": "av1_vaapi",
                })
            self.assertFalse(ok_empty)
            self.assertEqual(src.read_bytes(), orig_bytes)
            self.assertFalse(src.with_suffix(".transcoding.tmp.mkv").exists())

            def fake_run_larger(cmd, **kwargs):
                if "ffprobe" in str(cmd[0]):
                    return subprocess.CompletedProcess(cmd, 0, '{"streams":[]}', "")
                Path(cmd[-1]).write_bytes(b"TOO_BIG_" * 200)
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch("core.plan.subprocess.run", side_effect=fake_run_larger):
                ok_rb = execute_action({
                    "type": "transcode",
                    "src": str(src),
                    "dst": str(dst),
                    "backend": "vaapi",
                    "encoder": "av1_vaapi",
                })
            self.assertTrue(ok_rb)
            self.assertTrue(dst.exists())
            self.assertEqual(dst.stat().st_ino, src.stat().st_ino)

    def test_link_samefile_noop(self):
        """Link action with src == dst must succeed without unlinking the file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            f = Path(tmpdir) / "ep01.mkv"
            f.write_bytes(b"KEEP_ME")
            ok = execute_action({"type": "link", "src": str(f), "dst": str(f)})
            self.assertTrue(ok)
            self.assertEqual(f.read_bytes(), b"KEEP_ME")

    def test_host_profile_audio_options(self):
        """Verify audio_codec defaults ('opus' for compress/full, 'copy' for link/remux) and normalization."""
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "Show"
            src.mkdir()
            compress_default = build_host_profile(source_dir=src, mode="compress")
            self.assertEqual(compress_default["audio_codec"], "opus")

            link_default = build_host_profile(source_dir=src, mode="link")
            self.assertEqual(link_default["audio_codec"], "copy")

            profile = build_host_profile(
                source_dir=src,
                mode="compress",
                audio_codec="aac",
                audio_bitrate="128",
                audio_channels=2,
            )
            self.assertEqual(profile["audio_codec"], "aac")
            self.assertEqual(profile["audio_bitrate"], "128k")
            self.assertEqual(profile["audio_channels"], 2)

    def test_plan_validation_audio_fields(self):
        """Validate optional audio_codec and audio_channels on transcode actions."""
        valid = {
            "version": "1.0",
            "actions": [
                {
                    "type": "transcode",
                    "src": "/a.mkv",
                    "dst": "/b.mkv",
                    "audio_codec": "opus",
                    "audio_channels": 2,
                }
            ],
        }
        self.assertEqual(validate_plan(valid), [])

        invalid = {
            "version": "1.0",
            "actions": [
                {
                    "type": "transcode",
                    "src": "/a.mkv",
                    "dst": "/b.mkv",
                    "audio_codec": "invalid_codec",
                    "audio_channels": 0,
                }
            ],
        }
        self.assertEqual(len(validate_plan(invalid)), 2)

    def test_transcode_audio_opus_per_stream_and_layout_normalization(self):
        """Verify per-stream Opus encoding normalizes 5.1(side), copies existing Opus, and sets bitrates."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src = root / "ep01.mkv"
            dst = root / "out.mkv"
            src.write_bytes(b"ORIG_" * 100)

            probe_streams = [
                {"index": 1, "codec_name": "dts", "channels": 6, "channel_layout": "5.1(side)", "bit_rate": "1536000"},
                {"index": 2, "codec_name": "opus", "channels": 2, "channel_layout": "stereo"},
                {"index": 3, "codec_name": "aac", "channels": 2, "channel_layout": "stereo", "tags": {"BPS": "128000"}},
            ]
            captured_cmds = []

            def fake_run(cmd, **kwargs):
                captured_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"SMALL")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch("core.plan._probe_audio_streams", return_value=probe_streams), \
                 patch("core.plan._probe_subtitle_streams", return_value=[]), \
                 patch("core.plan.verify_media_output", return_value=[]), \
                 patch("core.plan.subprocess.run", side_effect=fake_run):
                ok = execute_action({
                    "type": "transcode",
                    "src": str(src),
                    "dst": str(dst),
                    "backend": "vaapi",
                    "encoder": "av1_vaapi",
                })

            self.assertTrue(ok)
            cmd = captured_cmds[0]
            # Default audio_codec for transcode is opus:
            # Stream 0: DTS 5.1(side) 1536k -> libopus 224k + normalized 5.1 layout
            self.assertIn("-c:a:0", cmd)
            self.assertEqual(cmd[cmd.index("-c:a:0") + 1], "libopus")
            self.assertEqual(cmd[cmd.index("-b:a:0") + 1], "224k")
            self.assertEqual(cmd[cmd.index("-filter:a:0") + 1], "aformat=channel_layouts=5.1")
            # Stream 1: already opus -> copied
            self.assertNotIn("-c:a:1", cmd)
            # Stream 2: already compact 128k AAC -> copied without lossy-to-lossy re-encode
            self.assertNotIn("-c:a:2", cmd)

    def test_transcode_audio_only_video_copy_and_downmix_via_apply_override(self):
        """Verify apply --audio-codec/--audio-channels override and encoder='copy' audio-only transcode."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src = root / "movie.mkv"
            dst = root / "movie_out.mkv"
            src.write_bytes(b"ORIG_" * 100)

            plan_file = root / "plan.json"
            plan_file.write_text(json.dumps({
                "version": "1.0",
                "actions": [{
                    "type": "transcode",
                    "src": str(src),
                    "dst": str(dst),
                    "encoder": "copy",
                }],
            }))

            probe_streams = [
                {"index": 1, "codec_name": "eac3", "channels": 6, "channel_layout": "5.1(side)"},
            ]
            captured_cmds = []

            def fake_run(cmd, **kwargs):
                captured_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"SMALL")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch("core.plan._probe_audio_streams", return_value=probe_streams), \
                 patch("core.plan._probe_subtitle_streams", return_value=[]), \
                 patch("core.plan.verify_media_output", return_value=[]), \
                 patch("core.plan.subprocess.run", side_effect=fake_run):
                ok = execute_plan(
                    plan_file,
                    audio_codec="aac",
                    audio_bitrate="160k",
                    audio_channels=2,
                )

            self.assertTrue(ok)
            cmd = captured_cmds[0]
            self.assertNotIn("-vaapi_device", cmd)
            self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy")
            self.assertEqual(cmd[cmd.index("-c:a:0") + 1], "aac")
            self.assertEqual(cmd[cmd.index("-b:a:0") + 1], "160k")
            self.assertEqual(cmd[cmd.index("-ac:a:0") + 1], "2")

    def test_muxpress_audio_compression_command_and_video_copy(self):
        """Verify muxpress builds Opus/AAC audio args and supports video-copy when video is already target."""
        from recipes.tools.muxpress.encoder import build_encode_command, compress_video
        from recipes.tools.muxpress.models import EncoderSettings

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src = root / "ep.mkv"
            tmp = root / "ep.temp.mkv"
            src.write_bytes(b"VIDEO_" * 100)

            settings = EncoderSettings(
                backend="vaapi",
                codec="av1",
                audio_codec="opus",
                audio_channels=2,
            )
            probe_data = {
                "streams": [
                    {"codec_type": "video", "codec_name": "av1"},
                    {"codec_type": "audio", "codec_name": "dts", "channels": 6, "channel_layout": "5.1(side)"},
                ]
            }

            cmd = build_encode_command(src, tmp, settings, video_copy=True)
            self.assertIn("-c:v", cmd)
            self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy")

            captured_cmds = []

            def fake_run(run_cmd, **kwargs):
                captured_cmds.append(run_cmd)
                Path(run_cmd[-1]).write_bytes(b"OK")
                return subprocess.CompletedProcess(run_cmd, 0, b"", b"")

            with patch("recipes.tools.muxpress.encoder.probe_file", return_value=probe_data), \
                 patch("recipes.tools.muxpress.probe.probe_file", return_value=probe_data), \
                 patch("recipes.tools.muxpress.encoder.subprocess.run", side_effect=fake_run):
                ok, msg = compress_video(src, settings)

            self.assertTrue(ok, msg)
            self.assertEqual(len(captured_cmds), 1)
            run_cmd = captured_cmds[0]
            self.assertEqual(run_cmd[run_cmd.index("-c:v") + 1], "copy")
            self.assertEqual(run_cmd[run_cmd.index("-c:a:0") + 1], "libopus")
            self.assertEqual(run_cmd[run_cmd.index("-b:a:0") + 1], "128k")
            self.assertEqual(run_cmd[run_cmd.index("-ac:a:0") + 1], "2")

    def test_transcode_and_remux_convert_mov_text_subtitles_to_srt_for_mkv(self):
        """MP4 mov_text subtitles must convert to srt when targeting Matroska (.mkv), while ass stays copied."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src = root / "Hannibal S02E03.mp4"
            dst = root / "Hannibal S02E03.mkv"
            src.write_bytes(b"MP4_ORIG_" * 100)

            sub_streams = [
                {"index": 5, "codec_name": "mov_text", "codec_tag_string": "tx3g"},
                {"index": 6, "codec_name": "ass", "codec_tag_string": ""},
                {"index": 7, "codec_name": "eia_608", "codec_tag_string": ""},
            ]
            captured_cmds = []

            def fake_run(cmd, **kwargs):
                captured_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"MKV")
                return subprocess.CompletedProcess(cmd, 0, b"", b"")

            with patch("core.plan._probe_audio_streams", return_value=[]), \
                 patch("core.plan._probe_subtitle_streams", return_value=sub_streams), \
                 patch("core.plan.subprocess.run", side_effect=fake_run):
                ok_transcode = execute_action({
                    "type": "transcode",
                    "src": str(src),
                    "dst": str(dst),
                    "backend": "vaapi",
                    "encoder": "av1_vaapi",
                })

            self.assertTrue(ok_transcode)
            t_cmd = captured_cmds[0]
            self.assertEqual(t_cmd[t_cmd.index("-c:s") + 1], "copy")
            self.assertEqual(t_cmd[t_cmd.index("-c:s:0") + 1], "srt")
            self.assertNotIn("-c:s:1", t_cmd)
            self.assertEqual(t_cmd[t_cmd.index("-c:s:2") + 1], "srt")

            # Also check ffmpeg fallback inside remux action when mkvmerge is unavailable
            captured_cmds.clear()
            orig_which = shutil.which

            def fake_which(name):
                if name == "mkvmerge":
                    return None
                if name == "ffmpeg":
                    return "/usr/bin/ffmpeg"
                return orig_which(name)

            with patch("core.plan.shutil.which", side_effect=fake_which), \
                 patch("core.plan._probe_subtitle_streams", return_value=sub_streams), \
                 patch("core.plan.subprocess.run", side_effect=fake_run):
                ok_remux = execute_action({
                    "type": "remux",
                    "src": str(src),
                    "dst": str(dst),
                })

            self.assertTrue(ok_remux)
            r_cmd = captured_cmds[0]
            self.assertEqual(r_cmd[r_cmd.index("-c:s:0") + 1], "srt")
            self.assertNotIn("-c:s:1", r_cmd)
            self.assertEqual(r_cmd[r_cmd.index("-c:s:2") + 1], "srt")

    def test_muxpress_converts_mov_text_subtitles_to_srt(self):
        """Verify muxpress converts mov_text/tx3g subtitles to srt across all encoder backends."""
        from recipes.tools.muxpress.encoder import build_encode_command, build_subtitle_args
        from recipes.tools.muxpress.models import EncoderSettings

        src = Path("/tmp/ep.mp4")
        tmp = Path("/tmp/ep.temp.mkv")
        sub_streams = [
            {"codec_type": "subtitle", "codec_name": "mov_text", "codec_tag_string": "tx3g"},
            {"codec_type": "subtitle", "codec_name": "srt", "codec_tag_string": ""},
        ]

        sub_args = build_subtitle_args(src, probe_data={"streams": sub_streams})
        self.assertEqual(sub_args, ["-c:s", "copy", "-c:s:0", "srt"])

        with patch("recipes.tools.muxpress.encoder.get_audio_streams", return_value=[]), \
             patch("recipes.tools.muxpress.encoder.get_subtitle_streams", return_value=sub_streams):
            for backend, video_copy in [("vaapi", False), ("nvenc", False), ("software", False), ("vaapi", True)]:
                cmd = build_encode_command(
                    src,
                    tmp,
                    EncoderSettings(backend=backend, codec="av1", audio_codec="opus"),
                    video_copy=video_copy,
                )
                self.assertEqual(cmd[cmd.index("-c:s") + 1], "copy")
                self.assertEqual(cmd[cmd.index("-c:s:0") + 1], "srt")
                self.assertNotIn("-c:s:1", cmd)

    def test_verify_media_output_catches_dropped_streams_and_duration(self):
        """Post-check must flag dropped streams and duration drift (skipping duration for samples)."""
        from core.plan import verify_media_output

        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "src.mkv"
            dst = Path(tmpdir) / "dst.mkv"
            src.write_bytes(b"a" * 100)
            dst.write_bytes(b"b" * 80)

            s_sum = {"duration": 1400.0, "size": 100, "video_count": 1, "audio_count": 2, "subtitle_count": 2}
            bad_sum = {"duration": 1200.0, "size": 80, "video_count": 1, "audio_count": 1, "subtitle_count": 2}
            with patch("core.plan.probe_media_summary", side_effect=[s_sum, bad_sum]):
                errs = verify_media_output(src, dst)
            self.assertEqual(len(errs), 2)
            self.assertTrue(any("Audio stream count" in e for e in errs))
            self.assertTrue(any("Duration mismatch" in e for e in errs))

            sample_sum = {"duration": 30.0, "size": 80, "video_count": 1, "audio_count": 2, "subtitle_count": 2}
            with patch("core.plan.probe_media_summary", side_effect=[s_sum, sample_sum]):
                self.assertEqual(verify_media_output(src, dst, is_sample=True), [])

    def test_journal_and_undo_restore_and_cleanup(self):
        """execute_plan writes journal.json with backups; undo_journal restores overwritten dst."""
        from core.plan import undo_journal

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src_new = root / "Downloads" / "ep01.mkv"
            src_new.parent.mkdir(parents=True)
            src_new.write_bytes(b"NEW_EP01_BYTES")

            new_dir = root / "Media" / "TV" / "Show (2025)" / "Season 01"
            dst_new = new_dir / "Show S01E01.mkv"
            existing_dst = root / "Media" / "existing.mkv"
            existing_dst.parent.mkdir(parents=True)
            existing_dst.write_bytes(b"OLD_EXISTING_BYTES")

            plan_file = root / "out" / "plan.json"
            plan_file.parent.mkdir(parents=True)
            plan_file.write_text(json.dumps({
                "actions": [
                    {"type": "mkdir", "path": str(new_dir)},
                    {"type": "link", "src": str(src_new), "dst": str(dst_new)},
                    {"type": "link", "src": str(src_new), "dst": str(existing_dst)},
                ]
            }))

            self.assertTrue(execute_plan(plan_file))
            journal = plan_file.parent / "journal.json"
            self.assertTrue(journal.is_file())
            self.assertTrue(dst_new.exists())
            self.assertEqual(existing_dst.read_bytes(), b"NEW_EP01_BYTES")

            self.assertTrue(undo_journal(journal))
            self.assertFalse(dst_new.exists())
            self.assertFalse(new_dir.exists())
            self.assertEqual(existing_dst.read_bytes(), b"OLD_EXISTING_BYTES")

    def test_watch_jobs_security_and_execution(self):
        """watch_jobs enforces allowed roots, rejects arbitrary types, and executes valid link jobs."""
        from core.watcher import watch_jobs

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            dl = root / "Downloads"
            media = root / "Media"
            ws = root / "workspace"
            dl.mkdir()
            media.mkdir()
            (ws / "jobs" / "pending").mkdir(parents=True)
            (ws / "host_profile.json").write_text(json.dumps({
                "host_input_path": str(dl),
                "host_output_path": str(media),
            }))

            src_ep = dl / "ep01.mkv"
            src_ep.write_bytes(b"EP01")

            # 1. Valid link using /media/input/... translation
            (ws / "jobs" / "pending" / "01_ok.json").write_text(json.dumps({
                "type": "link",
                "src": "/media/input/ep01.mkv",
                "dst": str(media / "Show S01E01.mkv"),
            }))
            # 2. Disallowed job type
            (ws / "jobs" / "pending" / "02_bad_type.json").write_text(json.dumps({
                "type": "shell",
                "cmd": "rm -rf /",
            }))
            # 3. Path traversal outside allowed output
            (ws / "jobs" / "pending" / "03_escape.json").write_text(json.dumps({
                "type": "link",
                "src": "/media/input/ep01.mkv",
                "dst": str(root / "escape.mkv"),
            }))

            rc = watch_jobs(ws, once=True)
            self.assertEqual(rc, 1)  # 2 rejected jobs

            ok_res = json.loads((ws / "jobs" / "done" / "01_ok.json").read_text())
            self.assertEqual(ok_res["status"], "ok")
            self.assertTrue((media / "Show S01E01.mkv").exists())
            self.assertIsNotNone(ok_res["journal"])

            bad_res = json.loads((ws / "jobs" / "done" / "02_bad_type.json").read_text())
            self.assertEqual(bad_res["status"], "rejected")

            esc_res = json.loads((ws / "jobs" / "done" / "03_escape.json").read_text())
            self.assertEqual(esc_res["status"], "rejected")
            self.assertFalse((root / "escape.mkv").exists())

    def test_sample_seconds_refuses_inplace_overwrite(self):
        """sample_seconds transcode must refuse src == dst so original is never truncated."""
        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "ep01.mkv"
            src.write_bytes(b"FULL_EPISODE")
            ok = execute_action({
                "type": "transcode",
                "src": str(src),
                "dst": str(src),
                "sample_seconds": 30,
            })
            self.assertFalse(ok)
            self.assertEqual(src.read_bytes(), b"FULL_EPISODE")

    def test_get_sandbox_status_parses_json(self):
        """get_sandbox_status detects existing persistent sandbox state from sbx ls --json."""
        from core.launcher import get_sandbox_status

        fake = subprocess.CompletedProcess(
            ["sbx", "ls", "--json"],
            0,
            json.dumps([{"name": "media-operator", "status": "stopped"}]),
            "",
        )
        with patch("core.launcher.subprocess.run", return_value=fake):
            self.assertEqual(get_sandbox_status("sbx", "media-operator"), "stopped")
            self.assertIsNone(get_sandbox_status("sbx", "nonexistent"))

    def test_shared_auth_kit_attached_by_default_and_toggleable(self):
        """run_sandbox_planner attaches antigravity-shared-kit by default and honors shared_auth=False."""
        from core.launcher import resolve_shared_auth_kit_path, run_sandbox_planner

        shared_ref = resolve_shared_auth_kit_path()
        self.assertEqual(shared_ref, "ghcr.io/retr0xcc/antigravity-shared-kit:latest")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            src = root / "Downloads" / "Show"
            out = root / "out"
            src.mkdir(parents=True)

            recorded = []

            def fake_run(cmd, **kwargs):
                recorded.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch("core.launcher.shutil.which", side_effect=lambda n: "/usr/bin/sbx" if n == "sbx" else None), \
                 patch("core.launcher.get_sandbox_status", return_value=None), \
                 patch("core.launcher.subprocess.run", side_effect=fake_run):
                run_sandbox_planner(
                    source_dir=src,
                    dest_dir=root / "Media",
                    out_dir=out,
                    headless=True,
                    shared_auth=True,
                )
            create_cmd = next(c for c in recorded if c[:2] == ["/usr/bin/sbx", "create"])
            self.assertIn(shared_ref, create_cmd)

            recorded.clear()
            with patch("core.launcher.shutil.which", side_effect=lambda n: "/usr/bin/sbx" if n == "sbx" else None), \
                 patch("core.launcher.get_sandbox_status", return_value=None), \
                 patch("core.launcher.subprocess.run", side_effect=fake_run):
                run_sandbox_planner(
                    source_dir=src,
                    dest_dir=root / "Media",
                    out_dir=out,
                    headless=True,
                    shared_auth=False,
                )
            create_cmd_off = next(c for c in recorded if c[:2] == ["/usr/bin/sbx", "create"])
            self.assertNotIn(shared_ref, create_cmd_off)

            recorded.clear()
            with patch("core.launcher.shutil.which", side_effect=lambda n: "/usr/bin/sbx" if n == "sbx" else None), \
                 patch("core.launcher.subprocess.run", side_effect=fake_run):
                run_sandbox_planner(
                    source_dir=src,
                    dest_dir=root / "Media",
                    out_dir=out,
                    headless=True,
                    ephemeral=True,
                    shared_auth=True,
                )
            run_cmd = next(c for c in recorded if c[:2] == ["/usr/bin/sbx", "run"])
            self.assertIn(shared_ref, run_cmd)

    def test_mount_root_scopes_prompt_and_watcher_translation(self):
        """mount_root mounts the shared disk root RO while scoping prompt and watcher paths to source."""
        from core.launcher import run_sandbox_planner
        from core.watcher import _load_host_profile_roots, _translate_sandbox_path

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            disk = root / "hdd"
            show = disk / "Media" / "TV" / "Show (2025)"
            dest = disk / "Media" / "TV"
            out = root / "out"
            outside = root / "outside"
            show.mkdir(parents=True)
            outside.mkdir(parents=True)

            recorded = []

            def fake_run(cmd, **kwargs):
                recorded.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch("core.launcher.shutil.which", side_effect=lambda n: "/usr/bin/sbx" if n == "sbx" else None), \
                 patch("core.launcher.get_sandbox_status", return_value=None), \
                 patch("core.launcher.subprocess.run", side_effect=fake_run):
                run_sandbox_planner(
                    source_dir=show,
                    dest_dir=dest,
                    out_dir=out,
                    mount_root=disk,
                    headless=True,
                )

            create_cmd = next(c for c in recorded if c[:2] == ["/usr/bin/sbx", "create"])
            exec_cmd = next(c for c in recorded if c[:2] == ["/usr/bin/sbx", "exec"])
            self.assertFalse(any(c[:2] == ["/usr/bin/sbx", "start"] for c in recorded))
            self.assertIn(f"{disk}:/media/input:ro", create_cmd)
            self.assertTrue(any("/media/input/Media/TV/Show (2025)" in a for a in exec_cmd))

            profile = json.loads((out / "host_profile.json").read_text(encoding="utf-8"))
            self.assertEqual(profile["host_mount_root"], str(disk))
            self.assertEqual(profile["sandbox_input_path"], "/media/input/Media/TV/Show (2025)")

            in_roots, out_roots, tx_root = _load_host_profile_roots(root / "workspace")
            self.assertEqual(in_roots, [show])
            self.assertEqual(out_roots, [dest])
            self.assertEqual(
                _translate_sandbox_path("/media/input/Media/TV/Show (2025)/ep01.mkv", tx_root),
                str(show / "ep01.mkv"),
            )

            # Reject source outside --mount-root
            rc, plan = run_sandbox_planner(
                source_dir=outside,
                dest_dir=dest,
                out_dir=out,
                mount_root=disk,
                headless=True,
            )
            self.assertEqual(rc, 1)
            self.assertIsNone(plan)

    def test_storage_config_from_dotenv_and_adaptive_mount(self):
        """resolve_storage_config loads MEDIA_ROOT, Downloads/, Media/, and launcher adapts automatically."""
        from core.config import resolve_storage_config
        from core.launcher import run_sandbox_planner

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            fake_repo = root / "repo"
            disk = root / "disk"
            dl = disk / "Downloads"
            md = disk / "Media"
            show = dl / "Show"
            out = root / "out"
            fake_repo.mkdir()
            show.mkdir(parents=True)
            md.mkdir(parents=True)

            (fake_repo / ".env").write_text(
                f'MEDIA_ROOT="{disk}"\nSANDBOX_NAME=custom-op\nSHARED_AUTH=false\n',
                encoding="utf-8",
            )
            saved = {k: os.environ.pop(k, None) for k in ("MEDIA_ROOT", "DOWNLOADS_DIR", "MEDIA_DIR", "SANDBOX_NAME", "SHARED_AUTH")}
            try:
                cfg = resolve_storage_config(fake_repo)
                self.assertTrue(cfg.env_exists)
                self.assertEqual(cfg.media_root, disk)
                self.assertEqual(cfg.downloads_dir, dl)
                self.assertEqual(cfg.media_dir, md)
                self.assertEqual(cfg.sandbox_name, "custom-op")
                self.assertFalse(cfg.shared_auth)
                self.assertEqual(cfg.validate(), [])

                recorded = []

                def fake_run(cmd, **kwargs):
                    recorded.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0, "", "")

                with patch("core.launcher.shutil.which", side_effect=lambda n: "/usr/bin/sbx" if n == "sbx" else None), \
                     patch("core.launcher.get_sandbox_status", return_value=None), \
                     patch("core.launcher.resolve_storage_config", return_value=cfg), \
                     patch("core.launcher.subprocess.run", side_effect=fake_run):
                    run_sandbox_planner(
                        source_dir=show,
                        dest_dir=None,
                        out_dir=out,
                        headless=True,
                    )

                create_cmd = next(c for c in recorded if c[:2] == ["/usr/bin/sbx", "create"])
                self.assertIn("custom-op", create_cmd)
                self.assertIn(f"{disk}:/media/input:ro", create_cmd)
                self.assertNotIn("ghcr.io/retr0xcc/antigravity-shared-kit:latest", create_cmd)

                profile = json.loads((out / "host_profile.json").read_text(encoding="utf-8"))
                self.assertEqual(profile["host_mount_root"], str(disk))
                self.assertEqual(profile["host_downloads_dir"], str(dl))
                self.assertEqual(profile["host_media_dir"], str(md))
                self.assertEqual(profile["host_output_path"], str(md))
                self.assertEqual(profile["sandbox_downloads_path"], "/media/input/Downloads")
                self.assertEqual(profile["sandbox_media_path"], "/media/input/Media")
                self.assertEqual(profile["sandbox_input_path"], "/media/input/Downloads/Show")
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
