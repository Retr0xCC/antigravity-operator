"""Strict declarative host job queue worker for Antigravity Media Operator.

Watches `<jobs_dir>/pending/*.json` written by a persistent SBX sandbox, executes
approved media actions natively on the host (with host GPU, os.link, shell=False,
ffprobe post-checks, and rollback journaling), and writes structured results to
`<jobs_dir>/done/<id>.json`.

Security model:
- Never executes arbitrary shell commands from job files.
- Accepts only declarative actions: probe, verify, link, remux, transcode, plan.
- Rejects any path outside configured allowed input/output roots (including symlink
  escapes and `..` traversal).
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from core.launcher import ensure_job_dirs
from core.plan import (
    PlanError,
    execute_action,
    probe_media_summary,
    validate_plan,
    verify_media_output,
    write_journal,
)


ALLOWED_JOB_TYPES = frozenset({"probe", "verify", "link", "remux", "transcode", "plan"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_within_roots(path: Path, roots: list[Path]) -> bool:
    """Return True if resolved path is equal to or nested inside at least one root."""
    if not roots:
        return True
    try:
        resolved = path.resolve(strict=False)
    except OSError:
        return False
    for root in roots:
        try:
            r_resolved = root.resolve(strict=False)
            resolved.relative_to(r_resolved)
            return True
        except ValueError:
            continue
    return False


def _translate_sandbox_path(raw_path: str, host_input_path: str | None) -> str:
    """Map `/media/input/...` back to host_input_path when host_profile provides it."""
    if host_input_path and (raw_path == "/media/input" or raw_path.startswith("/media/input/")):
        rel = raw_path[len("/media/input"):].lstrip("/")
        return str(Path(host_input_path) / rel) if rel else host_input_path
    return raw_path


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def _load_host_profile_roots(workspace_dir: Path | None) -> tuple[list[Path], list[Path], str | None]:
    """Load default allowed input/output roots from workspace/host_profile.json if present."""
    if not workspace_dir:
        return [], [], None
    profile_path = workspace_dir / "host_profile.json"
    if not profile_path.is_file():
        return [], [], None
    try:
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], [], None
    host_in = profile.get("host_input_path")
    host_mount_root = profile.get("host_mount_root") or host_in
    host_out = profile.get("host_output_path")
    in_roots = [Path(host_in).resolve()] if host_in else []
    out_roots = [Path(host_out).resolve()] if host_out else []
    return in_roots, out_roots, host_mount_root


def _check_action_paths(
    act: dict[str, Any],
    allow_input: list[Path],
    allow_output: list[Path],
    host_input_path: str | None,
) -> tuple[dict[str, Any], list[str]]:
    """Translate sandbox input paths and enforce allowed root boundaries."""
    errors: list[str] = []
    norm = dict(act)
    act_type = norm.get("type")

    if act_type == "mkdir":
        raw = str(norm.get("path") or "")
        p = Path(raw)
        if not p.is_absolute():
            errors.append(f"mkdir path must be absolute: {raw}")
        elif not _is_within_roots(p, allow_output):
            errors.append(f"mkdir path outside allowed output roots: {raw}")
        return norm, errors

    if "src" in norm and norm["src"]:
        src_str = _translate_sandbox_path(str(norm["src"]), host_input_path)
        norm["src"] = src_str
        src_p = Path(src_str)
        if not src_p.is_absolute():
            errors.append(f"src path must be absolute: {src_str}")
        elif not _is_within_roots(src_p, allow_input + allow_output):
            errors.append(f"src path outside allowed roots: {src_str}")

    if "dst" in norm and norm["dst"]:
        dst_str = str(norm["dst"])
        dst_p = Path(dst_str)
        if not dst_p.is_absolute():
            errors.append(f"dst path must be absolute: {dst_str}")
        elif not _is_within_roots(dst_p, allow_output):
            errors.append(f"dst path outside allowed output roots: {dst_str}")

    for list_key in ("audio", "subtitles"):
        if list_key in norm and isinstance(norm[list_key], list):
            mapped = []
            for item in norm[list_key]:
                item_str = _translate_sandbox_path(str(item), host_input_path)
                item_p = Path(item_str)
                if not item_p.is_absolute():
                    errors.append(f"{list_key} path must be absolute: {item_str}")
                elif not _is_within_roots(item_p, allow_input + allow_output):
                    errors.append(f"{list_key} path outside allowed roots: {item_str}")
                mapped.append(item_str)
            norm[list_key] = mapped

    return norm, errors


def process_job(
    job_path: Path,
    jobs_root: Path,
    *,
    allow_input: list[Path],
    allow_output: list[Path],
    host_input_path: str | None = None,
    dry_run: bool = False,
    log_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Process a single declarative job file and write result to jobs/done/<id>.json."""
    started_at = _utc_now()
    job_id = job_path.stem
    done_path = jobs_root / "done" / f"{job_id}.json"
    logs: list[str] = []
    errors: list[str] = []

    def report(msg: str) -> None:
        logs.append(msg)
        if log_cb:
            log_cb(msg)
        else:
            print(msg, flush=True)

    try:
        job = json.loads(job_path.read_text(encoding="utf-8"))
    except Exception as exc:
        result = {
            "id": job_id,
            "status": "rejected",
            "action": None,
            "started_at": started_at,
            "finished_at": _utc_now(),
            "logs": logs,
            "errors": [f"Invalid JSON job file: {exc}"],
            "journal": None,
            "probe": None,
        }
        _atomic_write_json(done_path, result)
        return result

    if not isinstance(job, dict):
        result = {
            "id": job_id,
            "status": "rejected",
            "action": None,
            "started_at": started_at,
            "finished_at": _utc_now(),
            "logs": logs,
            "errors": ["Job root must be a JSON object"],
            "journal": None,
            "probe": None,
        }
        _atomic_write_json(done_path, result)
        return result

    job_type = str(job.get("type") or job.get("action") or ("plan" if "actions" in job else "")).lower()
    if job_type not in ALLOWED_JOB_TYPES:
        result = {
            "id": job_id,
            "status": "rejected",
            "action": job_type or None,
            "started_at": started_at,
            "finished_at": _utc_now(),
            "logs": logs,
            "errors": [f"Unsupported job type '{job_type}'. Allowed: {sorted(ALLOWED_JOB_TYPES)}"],
            "journal": None,
            "probe": None,
        }
        _atomic_write_json(done_path, result)
        return result

    journal_path: Path | None = None
    probe_out: dict[str, Any] | None = None
    ok = False

    if job_type == "probe":
        norm, p_errs = _check_action_paths(job, allow_input, allow_output, host_input_path)
        if p_errs or not norm.get("src"):
            errors.extend(p_errs or ["probe job requires 'src'"])
            status = "rejected"
        else:
            src = Path(norm["src"])
            probe_out = probe_media_summary(src)
            ok = bool(probe_out)
            if not ok:
                errors.append(f"Could not probe media file: {src}")
            status = "ok" if ok else "error"

    elif job_type == "verify":
        norm, p_errs = _check_action_paths(job, allow_input, allow_output, host_input_path)
        if p_errs or not norm.get("src") or not norm.get("dst"):
            errors.extend(p_errs or ["verify job requires 'src' and 'dst'"])
            status = "rejected"
        else:
            v_errs = verify_media_output(
                Path(norm["src"]),
                Path(norm["dst"]),
                is_sample=bool(job.get("sample_seconds")),
            )
            probe_out = {
                "src": probe_media_summary(Path(norm["src"])),
                "dst": probe_media_summary(Path(norm["dst"])),
            }
            if v_errs:
                errors.extend(v_errs)
                status = "error"
            else:
                ok = True
                status = "ok"

    else:
        raw_actions = job.get("actions") if job_type == "plan" else [{**job, "type": job_type}]
        plan_obj = {"actions": raw_actions}
        v_errs = validate_plan(plan_obj)
        if v_errs:
            errors.extend(v_errs)
            status = "rejected"
        else:
            checked_actions: list[dict[str, Any]] = []
            path_errs: list[str] = []
            for idx, act in enumerate(raw_actions):
                norm, p_errs = _check_action_paths(act, allow_input, allow_output, host_input_path)
                if p_errs:
                    path_errs.extend(f"action[{idx}]: {e}" for e in p_errs)
                checked_actions.append(norm)

            if path_errs:
                errors.extend(path_errs)
                status = "rejected"
            else:
                eff_dry_run = dry_run or bool(job.get("dry_run", False))
                entries: list[dict[str, Any]] | None = None if eff_dry_run else []
                trash_dir = None if eff_dry_run else (jobs_root / "journals" / ".trash" / job_id)
                report(f"[JOB {job_id}] {job_type} ({len(checked_actions)} action(s), dry_run={eff_dry_run})")
                ok_count = 0
                for act in checked_actions:
                    if execute_action(
                        act,
                        dry_run=eff_dry_run,
                        progress_cb=report,
                        trash_dir=trash_dir,
                        journal_entries=entries,
                    ):
                        ok_count += 1
                ok = ok_count == len(checked_actions)
                if not ok:
                    errors.append(f"{len(checked_actions) - ok_count}/{len(checked_actions)} action(s) failed")
                if entries:
                    journal_path = jobs_root / "journals" / f"{job_id}.journal.json"
                    write_journal(
                        journal_path,
                        entries,
                        meta={"job_id": job_id, "job_type": job_type, "succeeded": ok_count, "total": len(checked_actions)},
                    )
                if job_type != "plan" and checked_actions[0].get("dst") and ok and not eff_dry_run:
                    probe_out = probe_media_summary(Path(checked_actions[0]["dst"]))
                status = "ok" if ok else "error"

    result = {
        "id": job_id,
        "status": status,
        "action": job_type,
        "started_at": started_at,
        "finished_at": _utc_now(),
        "logs": logs,
        "errors": errors,
        "journal": str(journal_path) if journal_path else None,
        "probe": probe_out,
    }
    _atomic_write_json(done_path, result)
    return result


def watch_jobs(
    workspace_dir: Path | str,
    *,
    jobs_dir: Path | str | None = None,
    allow_input: list[Path | str] | None = None,
    allow_output: list[Path | str] | None = None,
    interval: float = 1.0,
    dry_run: bool = False,
    once: bool = False,
) -> int:
    """Watch jobs/pending for declarative JSON jobs and execute them on the host."""
    ws = Path(workspace_dir).resolve()
    jobs_root = Path(jobs_dir).resolve() if jobs_dir else ensure_job_dirs(ws)
    for sub in ("pending", "running", "done"):
        (jobs_root / sub).mkdir(parents=True, exist_ok=True)

    prof_in, prof_out, host_in_str = _load_host_profile_roots(ws)
    eff_in = [Path(p).resolve() for p in allow_input] if allow_input else prof_in
    eff_out = [Path(p).resolve() for p in allow_output] if allow_output else prof_out

    if not eff_in or not eff_out:
        print(
            "[-] watch requires allowed input/output roots (pass --allow-input/--allow-output "
            "or ensure workspace/host_profile.json exists).",
            flush=True,
        )
        return 1

    print("=" * 72, flush=True)
    print("  Antigravity Media Operator: Host Job Watcher", flush=True)
    print("=" * 72, flush=True)
    print(f"  Jobs Dir:      {jobs_root}", flush=True)
    print(f"  Allow Input:   {', '.join(str(p) for p in eff_in)}", flush=True)
    print(f"  Allow Output:  {', '.join(str(p) for p in eff_out)}", flush=True)
    print(f"  Dry Run:       {dry_run}", flush=True)
    print(f"  Mode:          {'once' if once else f'poll every {interval}s (Ctrl+C to stop)'}", flush=True)
    print("=" * 72, flush=True)

    failed = 0
    try:
        while True:
            pending_files = sorted(
                p for p in (jobs_root / "pending").glob("*.json") if p.is_file()
            )
            for p_file in pending_files:
                run_file = jobs_root / "running" / p_file.name
                try:
                    os.replace(p_file, run_file)
                except OSError:
                    continue
                try:
                    res = process_job(
                        run_file,
                        jobs_root,
                        allow_input=eff_in,
                        allow_output=eff_out,
                        host_input_path=host_in_str,
                        dry_run=dry_run,
                    )
                    print(f"[JOB {res['id']}] -> {res['status'].upper()}", flush=True)
                    if res["status"] != "ok":
                        failed += 1
                finally:
                    try:
                        run_file.unlink()
                    except OSError:
                        pass

            if once:
                break
            time.sleep(max(0.1, interval))
    except KeyboardInterrupt:
        print("\n[!] Watcher stopped by user.", flush=True)
        return 0

    return 1 if failed else 0
