"""CLI entrypoint and subcommand dispatch for Antigravity Operator."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from core.config import DEFAULT_SANDBOX_NAME, StorageConfig, resolve_storage_config
from core.gpu import detect_gpu
from core.launcher import (
    resolve_default_dest,
    resolve_kit_path,
    resolve_shared_auth_kit_path,
    run_sandbox_planner,
)
from core.plan import execute_plan, load_plan, undo_journal, validate_plan, PlanError
from core.watcher import watch_jobs


def _resolve_source_path(raw_source: str, storage: StorageConfig) -> Path:
    """Resolve source path, allowing paths relative to MEDIA_ROOT from `.env`."""
    candidate = Path(raw_source).expanduser()
    if candidate.is_absolute():
        return candidate.resolve()
    resolved_cwd = candidate.resolve()
    if resolved_cwd.exists():
        return resolved_cwd
    if storage.media_root is not None:
        rel_root = (storage.media_root / candidate).resolve()
        if rel_root.exists():
            return rel_root
    return resolved_cwd


def cmd_doctor(args: argparse.Namespace) -> int:
    """Check host readiness for running Antigravity Operator."""
    print("==> Checking Host Environment for Antigravity Operator...")
    all_ok = True

    # 1. Sandbox Engine
    sbx_bin = shutil.which("sbx")
    docker_bin = shutil.which("docker")
    if sbx_bin:
        print(f"  [✓] Docker Sandboxes (sbx): {sbx_bin}")
    elif docker_bin:
        print(f"  [!] Docker Sandboxes (sbx): not found (fallback to docker: {docker_bin})")
    else:
        print("  [✗] Sandbox Engine: neither 'sbx' nor 'docker' found in PATH.")
        all_ok = False

    # 2. Host Media Tools
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    mkvmerge = shutil.which("mkvmerge")
    if ffmpeg and ffprobe:
        print(f"  [✓] Host FFmpeg & FFprobe:  {ffmpeg}")
    else:
        print("  [!] Host FFmpeg: not found on host (needed for host transcode execution).")

    if mkvmerge:
        print(f"  [✓] Host MKVToolNix:        {mkvmerge}")
    else:
        print("  [-] Host MKVToolNix:        not installed (ffmpeg used as remux fallback).")

    # 3. Hardware Acceleration
    gpu = detect_gpu()
    if gpu.is_hardware:
        av1_badge = " [AV1 Encode Supported]" if gpu.supports_av1 else ""
        print(f"  [✓] Hardware GPU:           {gpu.name} ({gpu.backend.upper()}){av1_badge}")
        if gpu.device_path:
            print(f"      DRI Device:             {gpu.device_path}")
        print(f"      Codecs:                 {', '.join(c.upper() for c in gpu.supported_codecs)}")
        print(f"      Default Encoder:        {gpu.recommended_encoder}")
    else:
        print(f"  [-] Hardware GPU:           None detected (fallback to CPU: {gpu.recommended_encoder})")

    # 4. Kit Location
    kit_path = resolve_kit_path()
    shared_kit_path = resolve_shared_auth_kit_path()
    print(f"  [✓] Media Operator Kit:     {kit_path}")
    print(f"  [✓] Shared Auth Kit:        {shared_kit_path}")

    # 5. Storage Config (.env)
    storage = resolve_storage_config()
    if storage.media_root is None:
        print(f"  [!] Storage (.env):         MEDIA_ROOT not set (copy .env.example to {storage.env_file})")
    else:
        print(f"  [✓] Storage (.env):         {storage.env_file if storage.env_exists else 'env vars'}")
        print(f"      MEDIA_ROOT (RO mount):  {storage.media_root}")
        dl_ok = storage.downloads_dir is not None and storage.downloads_dir.is_dir()
        md_ok = storage.media_dir is not None and storage.media_dir.is_dir()
        print(f"      [{'✓' if dl_ok else '✗'}] Downloads/:          {storage.downloads_dir}")
        print(f"      [{'✓' if md_ok else '✗'}] Media/:              {storage.media_dir}")
        storage_errors = storage.validate()
        if storage_errors:
            all_ok = False
            for err in storage_errors:
                print(f"      [✗] {err}")
    print(f"      Sandbox Name / Shared:  {storage.sandbox_name} (shared_auth={storage.shared_auth})")

    if all_ok:
        print("\nAll core host requirements are satisfied!")
        return 0
    else:
        print("\nSome components are missing. Review messages above.", file=sys.stderr)
        return 1


def cmd_plan(args: argparse.Namespace) -> int:
    """Run read-only sandbox planning to produce plan.json and summary.md."""
    storage = resolve_storage_config()
    src = _resolve_source_path(args.source, storage)
    dst = Path(args.dest).resolve() if args.dest else None
    out = Path(args.out or (Path.cwd() / "out")).resolve()

    ret, plan_file = run_sandbox_planner(
        source_dir=src,
        dest_dir=dst,
        out_dir=out,
        mode=args.mode,
        quality=args.quality,
        max_bitrate=args.max_bitrate,
        force_reencode=args.force_reencode,
        audio_codec=args.audio_codec,
        audio_bitrate=args.audio_bitrate,
        audio_channels=args.audio_channels,
        headless=getattr(args, "headless", False),
        custom_image=getattr(args, "image", None),
        shared_auth=False if getattr(args, "no_shared_auth", False) else None,
        mount_root=getattr(args, "mount_root", None),
        sandbox_name=getattr(args, "sandbox_name", None),
        ephemeral=getattr(args, "ephemeral", False),
        recreate=getattr(args, "recreate", False),
    )

    if plan_file and plan_file.is_file():
        print(f"[✓] Plan generated successfully: {plan_file}")
        print(f"    To execute this plan on host, run: bin/operate apply {plan_file}")
        return 0
    elif ret != 0:
        return ret
    else:
        print("[-] Sandbox finished, but no plan.json was generated.", file=sys.stderr)
        return 1


def cmd_watch(args: argparse.Namespace) -> int:
    """Run the declarative host job watcher for persistent SBX sandboxes."""
    ws = Path(args.workspace or (Path.cwd() / "workspace")).resolve()
    jobs_dir = Path(args.jobs_dir).resolve() if args.jobs_dir else None
    return watch_jobs(
        workspace_dir=ws,
        jobs_dir=jobs_dir,
        allow_input=args.allow_input or None,
        allow_output=args.allow_output or None,
        interval=args.interval,
        dry_run=args.dry_run,
        once=args.once,
    )


def cmd_undo(args: argparse.Namespace) -> int:
    """Undo mutations recorded in a journal.json file."""
    journal_file = Path(args.journal_file).resolve()
    try:
        ok = undo_journal(journal_file, dry_run=args.dry_run)
        return 0 if ok else 1
    except PlanError as e:
        print(f"[-] Undo error: {e}", file=sys.stderr)
        return 1


def cmd_apply(args: argparse.Namespace) -> int:
    """Safely apply a generated plan.json on the host filesystem."""
    plan_file = Path(args.plan_file).resolve()
    if not plan_file.is_file():
        print(f"[-] Plan file not found: {plan_file}", file=sys.stderr)
        return 1

    try:
        ok = execute_plan(
            plan_file,
            dry_run=args.dry_run,
            audio_codec=getattr(args, "audio_codec", None),
            audio_bitrate=getattr(args, "audio_bitrate", None),
            audio_channels=getattr(args, "audio_channels", None),
        )
        if ok:
            print("\n[✓] Plan execution completed successfully!")
            return 0
        else:
            print("\n[-] Plan execution finished with errors.", file=sys.stderr)
            return 1
    except PlanError as e:
        print(f"[-] Plan error: {e}", file=sys.stderr)
        return 1


def cmd_run(args: argparse.Namespace) -> int:
    """Full workflow: generate plan in read-only sandbox, then prompt to apply on host."""
    storage = resolve_storage_config()
    src = _resolve_source_path(args.source, storage)
    dst = Path(args.dest).resolve() if args.dest else None
    out = Path(args.out or (Path.cwd() / "out")).resolve()

    ret, plan_file = run_sandbox_planner(
        source_dir=src,
        dest_dir=dst,
        out_dir=out,
        mode=args.mode,
        quality=args.quality,
        max_bitrate=args.max_bitrate,
        force_reencode=args.force_reencode,
        audio_codec=args.audio_codec,
        audio_bitrate=args.audio_bitrate,
        audio_channels=args.audio_channels,
        headless=getattr(args, "headless", False),
        custom_image=getattr(args, "image", None),
        shared_auth=False if getattr(args, "no_shared_auth", False) else None,
        mount_root=getattr(args, "mount_root", None),
        sandbox_name=getattr(args, "sandbox_name", None),
        ephemeral=getattr(args, "ephemeral", False),
        recreate=getattr(args, "recreate", False),
    )

    if ret != 0 or not plan_file or not plan_file.is_file():
        print("[-] Planning failed or produced no plan.json.", file=sys.stderr)
        return ret or 1

    # Ask for confirmation unless --yes is specified
    if getattr(args, "yes", False):
        user_apply = True
    else:
        try:
            choice = input("Do you want to apply this plan on the host now? [y/N]: ").strip().lower()
            user_apply = choice in ("y", "yes")
        except (KeyboardInterrupt, EOFError):
            print("\nAborted.")
            return 1

    if not user_apply:
        print(f"Skipped execution. You can apply it later with: bin/operate apply {plan_file}")
        return 0

    return cmd_apply(
        argparse.Namespace(
            plan_file=str(plan_file),
            dry_run=args.dry_run,
            audio_codec=None,
            audio_bitrate=None,
            audio_channels=None,
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bin/operate",
        description="Antigravity Media Operator: Read-Only Sandbox Planner & Host Executor",
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Available subcommands")

    # Subcommand: doctor
    subparsers.add_parser("doctor", help="Check host readiness (GPU, SBX/Docker, media tools)")

    def add_audio_args(p: argparse.ArgumentParser, *, default_codec: str | None, codec_help: str):
        p.add_argument(
            "--audio-codec",
            choices=["copy", "opus", "aac"],
            default=default_codec,
            help=codec_help,
        )
        p.add_argument(
            "--audio-bitrate",
            default=None,
            help="Target audio bitrate (e.g. 128k, 192k). Default: auto-selected per channel count",
        )
        p.add_argument(
            "--audio-channels",
            type=int,
            default=None,
            help="Optional target audio channel count (e.g. 2 to downmix surround to stereo). Default: preserve original",
        )

    # Common arguments helper
    def add_planning_args(p: argparse.ArgumentParser):
        p.add_argument("source", help="Target media path (absolute or relative to MEDIA_ROOT from .env, e.g. Downloads/Show or Media/TV/Show)")
        p.add_argument("--mount-root", help="Override persistent read-only root mounted at /media/input:ro (defaults to MEDIA_ROOT from .env, or source)")
        p.add_argument("--dest", "-d", help="Target library destination directory on host (defaults to MEDIA_DIR from .env)")
        p.add_argument("--out", "-o", default="./out", help="Output directory for generated plan (default: ./out)")
        p.add_argument("--mode", "-m", choices=["link", "remux", "compress", "full"], default="link", help="Operating mode (default: link)")
        p.add_argument("--quality", "-q", type=int, default=None, help="Transcode target quality (global_quality/QP/CRF; default: 85 for av1_vaapi, 28 otherwise)")
        p.add_argument("--max-bitrate", type=int, help="Maximum video bitrate threshold in kbps")
        p.add_argument("--force-reencode", action="store_true", help="Force re-encoding even if codec matches")
        add_audio_args(
            p,
            default_codec=None,
            codec_help="Audio codec for compress/full modes: 'opus' (default), 'aac', or 'copy' (default for link/remux)",
        )
        p.add_argument("--image", help="Docker image for sandbox planner (default: auto-detected)")
        p.add_argument("--sandbox-name", default=None, help=f"Persistent SBX sandbox name (defaults to SANDBOX_NAME from .env, or {DEFAULT_SANDBOX_NAME})")
        p.add_argument("--recreate", action="store_true", help="Recreate the persistent sandbox from scratch")
        p.add_argument("--ephemeral", action="store_true", help="Use legacy one-shot --rm sandbox instead of persistent mode")
        p.add_argument("--no-shared-auth", action="store_true", help="Do not attach antigravity-shared-kit (keep Google auth/settings isolated)")
        p.add_argument("--headless", action="store_true", help="Run planning non-interactively and exit automatically")
        p.add_argument("--dry-run", action="store_true", help="Simulate execution without modifying files")

    # Subcommand: plan
    p_plan = subparsers.add_parser("plan", help="Generate plan.json inside read-only sandbox without applying")
    add_planning_args(p_plan)

    # Subcommand: apply
    p_apply = subparsers.add_parser("apply", help="Execute an existing plan.json on the host")
    p_apply.add_argument("plan_file", help="Path to plan.json")
    p_apply.add_argument("--dry-run", action="store_true", help="Simulate execution without modifying files")
    add_audio_args(
        p_apply,
        default_codec=None,
        codec_help="Override audio codec for transcode actions ('opus', 'aac', 'copy')",
    )

    # Subcommand: run
    p_run = subparsers.add_parser("run", help="Generate plan in sandbox, review summary, and apply on host")
    add_planning_args(p_run)
    p_run.add_argument("-y", "--yes", action="store_true", help="Automatically apply plan without interactive confirmation")

    # Subcommand: watch
    p_watch = subparsers.add_parser("watch", help="Watch workspace/jobs/pending for declarative host GPU jobs")
    p_watch.add_argument("--workspace", "-w", default="./workspace", help="Shared sandbox workspace dir (default: ./workspace)")
    p_watch.add_argument("--jobs-dir", help="Override jobs directory (default: <workspace>/jobs)")
    p_watch.add_argument("--allow-input", action="append", default=[], help="Allowed input root (repeatable; defaults to host_profile.json)")
    p_watch.add_argument("--allow-output", action="append", default=[], help="Allowed output root (repeatable; defaults to host_profile.json)")
    p_watch.add_argument("--interval", type=float, default=1.0, help="Polling interval in seconds (default: 1.0)")
    p_watch.add_argument("--dry-run", action="store_true", help="Simulate jobs without modifying files")
    p_watch.add_argument("--once", action="store_true", help="Process pending jobs once and exit")

    # Subcommand: undo
    p_undo = subparsers.add_parser("undo", help="Revert changes recorded in a journal.json file")
    p_undo.add_argument("journal_file", help="Path to journal.json")
    p_undo.add_argument("--dry-run", action="store_true", help="Preview undo operations without modifying files")

    args = parser.parse_args(argv)

    if not args.subcommand:
        parser.print_help()
        return 0

    if args.subcommand == "doctor":
        return cmd_doctor(args)
    elif args.subcommand == "plan":
        return cmd_plan(args)
    elif args.subcommand == "apply":
        return cmd_apply(args)
    elif args.subcommand == "run":
        return cmd_run(args)
    elif args.subcommand == "watch":
        return cmd_watch(args)
    elif args.subcommand == "undo":
        return cmd_undo(args)

    return 0


if __name__ == "__main__":
    sys.exit(main())
