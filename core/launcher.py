"""Launcher module for running Antigravity Media Operator planning inside SBX.

Prepares host hardware profile, provisions workspace and output directories,
mounts media strictly in Read-Only (:ro) mode via native Docker Sandboxes (sbx)
positional workspaces, and dispatches the planning agent.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from core.gpu import detect_gpu


DEFAULT_BASE_AGENT = "shell"
DEFAULT_SANDBOX_NAME = "media-operator"
DEFAULT_BASE_KIT = "ghcr.io/retr0xcc/antigravity-kit:latest"
DEFAULT_MIXIN_KIT = "ghcr.io/retr0xcc/media-operator-kit:latest"
DEFAULT_MEDIA_IMAGE = "ghcr.io/retr0xcc/antigravity-sbx-patched:media"
DEFAULT_TEMPLATE_IMAGE = "ghcr.io/retr0xcc/antigravity-sbx-patched:media"
FALLBACK_TEMPLATE_IMAGE = "ghcr.io/retr0xcc/antigravity-sbx-patched:latest"


def ensure_job_dirs(workspace_dir: Path) -> Path:
    """Ensure workspace/jobs/{pending,running,done} exist and return jobs root."""
    jobs_root = workspace_dir / "jobs"
    for sub in ("pending", "running", "done"):
        (jobs_root / sub).mkdir(parents=True, exist_ok=True)
    return jobs_root


def get_sandbox_status(sbx_bin: str, name: str) -> str | None:
    """Return sandbox status string ('running', 'stopped', etc.) or None if absent."""
    try:
        res = subprocess.run(
            [sbx_bin, "ls", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            parsed = json.loads(res.stdout)
            items = parsed if isinstance(parsed, list) else parsed.get("sandboxes", [])
            for item in items:
                if isinstance(item, dict) and item.get("name") == name:
                    return str(item.get("status") or item.get("state") or "unknown").lower()
            return None
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError):
        pass

    try:
        res = subprocess.run(
            [sbx_bin, "ls", "-q"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            names = [line.strip() for line in res.stdout.splitlines() if line.strip()]
            if name in names:
                return "unknown"
    except (subprocess.SubprocessError, OSError):
        pass
    return None


def resolve_default_dest(source_dir: Path | str) -> Path:
    """Resolve default library destination when --dest is omitted.

    If `source_dir` is located inside a `Downloads` directory, route output to
    the sibling `Media` directory instead of creating library folders inside
    `Downloads`. Otherwise fall back to `source_dir.parent`.
    """
    resolved = Path(source_dir).resolve()
    parts = resolved.parts
    for idx, part in enumerate(parts):
        if part.lower() == "downloads" and idx > 0:
            storage_root = Path(*parts[:idx])
            for candidate in ("Media", "media"):
                candidate_path = storage_root / candidate
                if candidate_path.is_dir():
                    return candidate_path
            return storage_root / "Media"
    return resolved.parent


def default_quality_for_encoder(encoder: str) -> int:
    """Return sensible default quality parameter for the given encoder.

    VA-API AV1 (`av1_vaapi`) uses `-global_quality` on the 0-255 AV1 quantizer
    index scale (where 28 is near-lossless and bloats files); 85 targets good
    size reduction. Other encoders (HEVC/NVENC/CPU) use 0-51/0-63 where 28 is standard.
    """
    return 85 if encoder == "av1_vaapi" else 28


def normalize_audio_bitrate(bitrate: str | int | None) -> str | None:
    """Normalize audio bitrate into FFmpeg notation (e.g. 128 -> '128k')."""
    if bitrate is None:
        return None
    val = str(bitrate).strip()
    if not val:
        return None
    return f"{val}k" if val.isdigit() else val


def default_audio_codec_for_mode(mode: str) -> str:
    """Return default audio codec for the given operating mode."""
    return "opus" if mode in ("compress", "full") else "copy"


def build_host_profile(
    source_dir: Path,
    dest_dir: Path | None = None,
    mode: str = "link",
    quality: int | None = None,
    max_bitrate: int | None = None,
    force_reencode: bool = False,
    audio_codec: str | None = None,
    audio_bitrate: str | int | None = None,
    audio_channels: int | None = None,
) -> dict:
    """Build host hardware and storage context for the sandbox agent."""
    gpu = detect_gpu()
    resolved_dest = dest_dir.resolve() if dest_dir is not None else resolve_default_dest(source_dir)
    effective_quality = (
        quality if quality is not None else default_quality_for_encoder(gpu.recommended_encoder)
    )
    effective_audio_codec = (audio_codec or default_audio_codec_for_mode(mode)).lower()
    return {
        "host_input_path": str(source_dir.resolve()),
        "host_output_path": str(resolved_dest),
        "mode": mode,
        "quality": effective_quality,
        "max_bitrate": max_bitrate,
        "force_reencode": force_reencode,
        "audio_codec": effective_audio_codec,
        "audio_bitrate": normalize_audio_bitrate(audio_bitrate),
        "audio_channels": audio_channels,
        "gpu": gpu.to_dict(),
    }


def write_host_profile(target_dir: Path, profile: dict) -> Path:
    """Save host_profile.json in the specified directory."""
    target_dir.mkdir(parents=True, exist_ok=True)
    profile_path = target_dir / "host_profile.json"
    profile_path.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
    return profile_path


def resolve_base_kit_path() -> str:
    """Find local base antigravity kit directory or fallback to remote OCI reference."""
    repo_root = Path(__file__).resolve().parent.parent
    neighbor_base = repo_root.parent / "antigravity-sbx-patched" / "kits" / "antigravity"
    if neighbor_base.is_dir() and (neighbor_base / "spec.yaml").is_file():
        return str(neighbor_base.resolve())
    return DEFAULT_BASE_KIT


def resolve_kit_path() -> str:
    """Find local media-operator mixin kit directory or fallback to remote OCI reference."""
    repo_root = Path(__file__).resolve().parent.parent

    # 1. Check neighbor antigravity-sbx-patched
    neighbor_kit = repo_root.parent / "antigravity-sbx-patched" / "kits" / "media-operator"
    if neighbor_kit.is_dir() and (neighbor_kit / "spec.yaml").is_file():
        return str(neighbor_kit.resolve())

    # 2. Check local fallback if present
    local_kit = repo_root / "kits" / "media-operator"
    if local_kit.is_dir() and (local_kit / "spec.yaml").is_file():
        return str(local_kit.resolve())

    return DEFAULT_MIXIN_KIT


def get_effective_image(custom_image: str | None = None) -> str:
    """Return the configured template image for the sandbox."""
    if custom_image:
        return custom_image

    docker_bin = shutil.which("docker")
    if docker_bin:
        for candidate in [DEFAULT_MEDIA_IMAGE, FALLBACK_TEMPLATE_IMAGE]:
            try:
                res = subprocess.run(
                    [docker_bin, "image", "inspect", candidate],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if res.returncode == 0:
                    return candidate
            except Exception:
                pass

    return DEFAULT_MEDIA_IMAGE


def run_sandbox_planner(
    source_dir: Path | str,
    dest_dir: Path | str | None,
    out_dir: Path | str,
    mode: str = "link",
    quality: int | None = None,
    max_bitrate: int | None = None,
    force_reencode: bool = False,
    audio_codec: str | None = None,
    audio_bitrate: str | int | None = None,
    audio_channels: int | None = None,
    headless: bool = False,
    custom_image: str | None = None,
    base_kit_ref: str | None = None,
    mixin_kit_ref: str | None = None,
    sandbox_name: str = DEFAULT_SANDBOX_NAME,
    ephemeral: bool = False,
    recreate: bool = False,
) -> tuple[int, Path | None]:
    """Launch the read-only sandbox planner using Docker Sandboxes (sbx) to generate plan.json.

    By default uses a persistent named sandbox (`media-operator`) so the image and
    agent context stay warm across runs. Pass `ephemeral=True` for legacy one-shot
    behavior (`--rm`) or `recreate=True` to rebuild the named sandbox from scratch.

    Architecture:
      - Primary Workspace: <workspace> (RW) containing AGENTS.md, host_profile.json, jobs/
      - Extra Output Mount: <out>:/media/output (RW) for plan.json, summary.md, apply.sh
      - Extra Input Mount:  <source>:/media/input:ro (strict RO hardware protection)

    Returns:
        (returncode, plan_json_path or None)
    """
    src = Path(source_dir).resolve()
    dst = Path(dest_dir).resolve() if dest_dir is not None else resolve_default_dest(src)
    out = Path(out_dir).resolve()
    workspace = out.parent / "workspace"

    if not src.exists():
        print(f"[-] Source directory does not exist: {src}", file=sys.stderr)
        return 1, None

    out.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    jobs_root = ensure_job_dirs(workspace)

    # 1. Prepare host hardware & storage context
    profile = build_host_profile(
        source_dir=src,
        dest_dir=dst,
        mode=mode,
        quality=quality,
        max_bitrate=max_bitrate,
        force_reencode=force_reencode,
        audio_codec=audio_codec,
        audio_bitrate=audio_bitrate,
        audio_channels=audio_channels,
    )
    profile["jobs_dir"] = str(jobs_root)
    profile["sandbox_name"] = sandbox_name
    write_host_profile(out, profile)
    write_host_profile(workspace, profile)

    # 2. Resolve Kits and copy AGENTS.md instructions
    eff_base_agent = base_kit_ref or DEFAULT_BASE_AGENT
    eff_mixin_kit = mixin_kit_ref or resolve_kit_path()
    eff_image = get_effective_image(custom_image)

    # Use master AGENTS.md from operator repo if present, else fallback to kit
    master_agents = Path(__file__).resolve().parent / "AGENTS.md"
    kit_agents = Path(eff_mixin_kit) / "AGENTS.md"
    src_agents = master_agents if master_agents.is_file() else kit_agents

    if src_agents.is_file():
        shutil.copy2(src_agents, workspace / "AGENTS.md")
        shutil.copy2(src_agents, out / "AGENTS.md")

    # 3. Detect Sandbox Runner (sbx preferred, docker engine fallback)
    sbx_bin = shutil.which("sbx")
    docker_bin = shutil.which("docker")

    if not sbx_bin and not docker_bin:
        print("[-] Neither 'sbx' (Docker Sandboxes) nor 'docker' engine found in PATH.", file=sys.stderr)
        return 1, None

    initial_prompt = (
        "Inspect all files in /media/input and generate /media/output/plan.json, "
        "/media/output/summary.md, and /media/output/apply.sh strictly according to "
        "/media/output/host_profile.json and your AGENTS.md instructions.\n\n"
        "MANDATORY REQUIREMENT: You MUST perform a Web Search on IMDb (site:imdb.com) to find "
        "the canonical international English title, release year, and season/episode guide for "
        "the media. Never blindly use raw folder names or Japanese Romaji without verifying the "
        "official IMDb title (e.g. map 'Koukaku Kidoutai' -> 'The Ghost in the Shell'). "
        "Document the resolved IMDb title, year, and URL in /media/output/summary.md."
    )
    prompt_flag = f"--prompt={initial_prompt}" if headless else f"--prompt-interactive={initial_prompt}"

    print("=" * 72)
    print("  Antigravity Media Operator: Read-Only Planning Sandbox (SBX)")
    print("=" * 72)
    print(f"  Source (Read-Only): {src}")
    print(f"  Target Destination: {dst}")
    print(f"  Workspace Dir:      {workspace}")
    print(f"  Plan Output Dir:    {out}")
    print(f"  Operating Mode:     {mode.upper()}")
    if profile["audio_codec"] != "copy":
        br_note = profile["audio_bitrate"] or "auto"
        ch_note = f", ch={profile['audio_channels']}" if profile["audio_channels"] else ""
        print(f"  Audio Compression:  {profile['audio_codec'].upper()} ({br_note}{ch_note})")
    print(f"  Host GPU:           {profile['gpu']['name']} ({profile['gpu']['backend'].upper()})")
    print(f"  Sandbox Runner:     {'Docker Sandboxes (sbx)' if sbx_bin else 'Docker Engine (fallback)'}")
    print(f"  Sandbox Name:       {sandbox_name} ({'ephemeral' if ephemeral else 'persistent'})")
    print(f"  Base Agent:         {eff_base_agent}")
    print(f"  Mixin Kit:          {eff_mixin_kit}")
    print(f"  Job Queue Dir:      {jobs_root}")
    print(f"  Execution Mode:     {'Headless (Auto-exit)' if headless else 'Interactive TUI'}")
    print("=" * 72 + "\n")

    if sbx_bin:
        is_tty = sys.stdin.isatty() and sys.stdout.isatty()
        if ephemeral:
            subprocess.run(
                [sbx_bin, "rm", "-f", sandbox_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            cmd = [
                sbx_bin, "run",
                "--rm",
                "--name", sandbox_name,
                "--template", eff_image,
                "--kit", eff_mixin_kit,
            ]
            for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
                if os.environ.get(key):
                    cmd.extend(["-e", key])
            cmd.extend([
                eff_base_agent,
                str(workspace),
                f"{out}:/media/output",
                f"{src}:/media/input:ro",
                "--",
            ])
            if eff_base_agent == "shell":
                agy_cmd = f"exec agy --dangerously-skip-permissions {shlex.quote(prompt_flag)}"
                cmd.extend(["-l", "-c", agy_cmd])
            else:
                cmd.extend(["--dangerously-skip-permissions", prompt_flag])
        else:
            existing_status = get_sandbox_status(sbx_bin, sandbox_name)
            if recreate and existing_status is not None:
                print(f"[*] Recreating persistent sandbox '{sandbox_name}'...")
                subprocess.run([sbx_bin, "rm", "-f", sandbox_name], check=False)
                existing_status = None

            if existing_status is None:
                print(f"[*] Creating persistent sandbox '{sandbox_name}'...")
                create_cmd = [
                    sbx_bin, "create",
                    "--name", sandbox_name,
                    "--template", eff_image,
                    "--kit", eff_mixin_kit,
                ]
                for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
                    if os.environ.get(key):
                        create_cmd.extend(["-e", key])
                create_cmd.extend([
                    eff_base_agent,
                    str(workspace),
                    f"{out}:/media/output",
                    f"{src}:/media/input:ro",
                ])
                c_res = subprocess.run(create_cmd)
                if c_res.returncode != 0:
                    return c_res.returncode, None
                existing_status = "stopped"
            else:
                print(f"[*] Reusing persistent sandbox '{sandbox_name}' (status: {existing_status})")

            if "running" not in existing_status:
                s_res = subprocess.run([sbx_bin, "start", sandbox_name])
                if s_res.returncode != 0:
                    return s_res.returncode, None

            cmd = [sbx_bin, "exec"]
            if not headless and is_tty:
                cmd.append("-it")
            elif not headless:
                cmd.append("-i")
            cmd.extend([sandbox_name, "agy", "--dangerously-skip-permissions", prompt_flag])
    else:
        # Fallback to direct Docker if sbx is not installed
        is_tty = sys.stdin.isatty() and sys.stdout.isatty()
        cmd = [
            docker_bin, "run",
            "--rm",
            "--name", "agy-media-planner",
            "-w", "/media/output",
            "-v", f"{src}:/media/input:ro",
            "-v", f"{out}:/media/output:rw",
        ]

        if not headless and is_tty:
            cmd.insert(2, "-it")
        elif not headless:
            cmd.insert(2, "-i")

        host_gemini = Path(os.environ.get("GEMINI_HOME", Path.home() / ".gemini")).resolve()
        if host_gemini.is_dir():
            cmd.extend(["-v", f"{host_gemini}:/home/agent/.gemini"])

        for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
            val = os.environ.get(key)
            if val:
                cmd.extend(["-e", f"{key}={val}"])

        cmd.extend([
            eff_image,
            "agy",
            "--dangerously-skip-permissions",
            prompt_flag,
        ])

    try:
        res = subprocess.run(cmd)
        ret = res.returncode
    except KeyboardInterrupt:
        print("\n[!] Planning aborted by user.")
        return 130, None
    except Exception as e:
        print(f"[-] Sandbox execution error: {e}", file=sys.stderr)
        return 1, None

    # Sync any artifacts saved directly in workspace to out
    for fname in ("plan.json", "summary.md", "apply.sh"):
        ws_file = workspace / fname
        out_file = out / fname
        if ws_file.is_file() and not out_file.is_file():
            try:
                shutil.copy2(ws_file, out_file)
            except Exception:
                pass

    summary_file = out / "summary.md"
    if summary_file.is_file():
        print("\n" + "=" * 72)
        print("  Generated Plan Summary")
        print("=" * 72)
        try:
            print(summary_file.read_text(encoding="utf-8"))
        except Exception:
            pass
        print("=" * 72 + "\n")

    plan_json = out / "plan.json"
    if plan_json.is_file() and plan_json.stat().st_size > 0:
        return ret, plan_json
    return ret, None
