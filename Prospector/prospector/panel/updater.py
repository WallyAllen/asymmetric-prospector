"""Detección y aplicación segura de actualizaciones desde Git / GitHub."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from ..config import BASE_DIR

REPO_URL = "https://github.com/WallyAllen/asymmetric-prospector"
GITHUB_COMMIT_API = "https://api.github.com/repos/WallyAllen/asymmetric-prospector/commits/master"
CACHE_TTL_S = 300.0

RunnerFn = Callable[[list[str], Path, float], tuple[int, str, str]]
OpenerFn = Callable[[urllib.request.Request, float], object]

_cache_lock = threading.Lock()
_cache: dict[str, object] = {"ts": 0.0, "data": None}


def invalidate_cache() -> None:
    with _cache_lock:
        _cache["ts"] = 0.0
        _cache["data"] = None


def _default_runner(cmd: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "Tiempo de espera agotado al ejecutar el comando."
    except OSError as exc:
        return 1, "", str(exc)


def _default_opener(req: urllib.request.Request, timeout: float):
    return urllib.request.urlopen(req, timeout=timeout)


def _find_repo_root(start_dir: Path, run: RunnerFn, has_custom_runner: bool) -> Path | None:
    if not has_custom_runner and shutil.which("git") is None:
        return None
    rc, out, _ = run(["git", "rev-parse", "--show-toplevel"], start_dir, 5.0)
    if rc != 0:
        return None
    raw = out.strip()
    return Path(raw) if raw else None


def _resolve_upstream(
    repo_root: Path,
    branch: str,
    run: RunnerFn,
) -> tuple[str, str, str] | None:
    rc, out, _ = run(
        ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"],
        repo_root,
        5.0,
    )
    upstream = out.strip()
    if rc == 0 and "/" in upstream:
        remote, remote_branch = upstream.split("/", 1)
        return remote, remote_branch, upstream

    if branch == "master":
        rc_rem, rem_out, _ = run(["git", "remote"], repo_root, 5.0)
        remotes = [line.strip() for line in rem_out.splitlines() if line.strip()]
        if rc_rem == 0 and "origin" in remotes:
            return "origin", "master", "origin/master"

    return None


def _check_github_readonly(opener_fn: OpenerFn) -> dict:
    req = urllib.request.Request(
        GITHUB_COMMIT_API,
        headers={
            "User-Agent": "Prospector-Updater/1.0",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with opener_fn(req, 6.0) as resp:  # type: ignore[attr-defined]
            raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw else {}
        sha = str(payload.get("sha") or "")[:7]
        msg = str((payload.get("commit") or {}).get("message") or "").splitlines()[0].strip()
        commits = [{"sha": sha, "message": msg}] if sha else []
        return {
            "ok": True,
            "mode": "github_readonly",
            "local_sha": None,
            "remote_sha": sha or None,
            "behind": 0,
            "ahead": 0,
            "dirty": False,
            "has_update": False,
            "can_update": False,
            "block_reason": "Esta copia no usa Git; descargá la versión nueva desde GitHub.",
            "commits": commits,
            "repo_url": REPO_URL,
        }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            "ok": False,
            "offline": True,
            "mode": "github_readonly",
            "local_sha": None,
            "remote_sha": None,
            "has_update": False,
            "can_update": False,
            "repo_url": REPO_URL,
            "error": str(exc),
        }


def check_updates(
    force: bool = False,
    start_dir: Path = BASE_DIR,
    runner: RunnerFn | None = None,
    opener: OpenerFn | None = None,
) -> dict:
    """Consulta si existen commits nuevos en el remoto sin bloquear ni modificar archivos."""
    use_cache = runner is None and opener is None and not force and start_dir == BASE_DIR
    if use_cache:
        with _cache_lock:
            cached = _cache.get("data")
            ts = float(_cache.get("ts") or 0.0)
            if isinstance(cached, dict) and time.monotonic() - ts < CACHE_TTL_S:
                return dict(cached)

    run = runner or _default_runner
    open_fn = opener or _default_opener
    repo_root = _find_repo_root(start_dir, run, has_custom_runner=runner is not None)

    if repo_root is None:
        result = _check_github_readonly(open_fn)
        if use_cache and result.get("ok"):
            with _cache_lock:
                _cache["ts"] = time.monotonic()
                _cache["data"] = dict(result)
        return result

    _, sha_out, _ = run(["git", "rev-parse", "--short", "HEAD"], repo_root, 5.0)
    local_sha = sha_out.strip() or None

    rc_br, br_out, _ = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo_root, 5.0)
    branch = br_out.strip() if rc_br == 0 else "HEAD"

    upstream_info = _resolve_upstream(repo_root, branch, run) if branch != "HEAD" else None
    if branch == "HEAD" or upstream_info is None:
        result = {
            "ok": True,
            "mode": "git",
            "local_sha": local_sha,
            "remote_sha": None,
            "branch": branch,
            "behind": 0,
            "ahead": 0,
            "dirty": False,
            "has_update": False,
            "can_update": False,
            "block_reason": "Rama sin seguimiento remoto.",
            "commits": [],
            "repo_url": REPO_URL,
        }
        return result

    remote, remote_branch, upstream_ref = upstream_info
    rc_fetch, _, err_fetch = run(["git", "fetch", "--quiet", remote, remote_branch], repo_root, 12.0)
    if rc_fetch != 0:
        return {
            "ok": False,
            "offline": True,
            "mode": "git",
            "local_sha": local_sha,
            "remote_sha": None,
            "branch": branch,
            "upstream": upstream_ref,
            "has_update": False,
            "can_update": False,
            "repo_url": REPO_URL,
            "error": err_fetch.strip() or "No pude consultar el repositorio remoto.",
        }

    _, behind_out, _ = run(["git", "rev-list", "--count", f"HEAD..{upstream_ref}"], repo_root, 5.0)
    _, ahead_out, _ = run(["git", "rev-list", "--count", f"{upstream_ref}..HEAD"], repo_root, 5.0)
    _, rem_sha_out, _ = run(["git", "rev-parse", "--short", upstream_ref], repo_root, 5.0)
    _, status_out, _ = run(["git", "status", "--porcelain", "--untracked-files=no"], repo_root, 5.0)

    behind = int(behind_out.strip()) if behind_out.strip().isdigit() else 0
    ahead = int(ahead_out.strip()) if ahead_out.strip().isdigit() else 0
    remote_sha = rem_sha_out.strip() or None
    dirty = bool(status_out.strip())

    commits: list[dict[str, str]] = []
    if behind > 0:
        rc_log, log_out, _ = run(
            ["git", "log", "--format=%h%x09%s", "-n", "5", f"HEAD..{upstream_ref}"],
            repo_root,
            5.0,
        )
        if rc_log == 0:
            for line in log_out.splitlines():
                if "\t" in line:
                    sha_part, msg_part = line.split("\t", 1)
                    commits.append({"sha": sha_part.strip(), "message": msg_part.strip()})

    has_update = behind > 0
    block_reason: str | None = None
    if dirty:
        block_reason = "Hay cambios locales sin guardar en archivos del proyecto."
    elif ahead > 0:
        block_reason = "Tu rama tiene commits locales sin subir."

    can_update = has_update and ahead == 0 and not dirty

    result = {
        "ok": True,
        "mode": "git",
        "local_sha": local_sha,
        "remote_sha": remote_sha,
        "branch": branch,
        "upstream": upstream_ref,
        "behind": behind,
        "ahead": ahead,
        "dirty": dirty,
        "has_update": has_update,
        "can_update": can_update,
        "block_reason": block_reason,
        "commits": commits,
        "repo_url": REPO_URL,
    }

    if use_cache:
        with _cache_lock:
            _cache["ts"] = time.monotonic()
            _cache["data"] = dict(result)

    return result


def apply_update(
    start_dir: Path = BASE_DIR,
    busy_check: Callable[[], bool] | None = None,
    runner: RunnerFn | None = None,
) -> tuple[int, dict]:
    """Aplica `git pull --ff-only` si el repo está limpio y sin búsquedas activas."""
    if busy_check and busy_check():
        return 409, {
            "ok": False,
            "error": "Hay una búsqueda en curso. Esperá a que termine antes de actualizar.",
        }

    run = runner or _default_runner
    repo_root = _find_repo_root(start_dir, run, has_custom_runner=runner is not None)
    if repo_root is None:
        return 409, {
            "ok": False,
            "error": "Esta copia no usa Git; descargá la versión nueva desde GitHub.",
            "repo_url": REPO_URL,
        }

    rc_br, br_out, _ = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo_root, 5.0)
    branch = br_out.strip() if rc_br == 0 else "HEAD"
    upstream_info = _resolve_upstream(repo_root, branch, run) if branch != "HEAD" else None
    if branch == "HEAD" or upstream_info is None:
        return 409, {
            "ok": False,
            "error": "Rama sin seguimiento remoto.",
        }

    _, status_out, _ = run(["git", "status", "--porcelain", "--untracked-files=no"], repo_root, 5.0)
    if status_out.strip():
        return 409, {
            "ok": False,
            "error": "Hay cambios locales sin guardar en archivos del proyecto.",
        }

    _, before_out, _ = run(["git", "rev-parse", "HEAD"], repo_root, 5.0)
    before_sha = before_out.strip()

    remote, remote_branch, _ = upstream_info
    rc_fetch, _, err_fetch = run(["git", "fetch", "--quiet", remote, remote_branch], repo_root, 20.0)
    if rc_fetch != 0:
        return 409, {
            "ok": False,
            "error": err_fetch.strip() or "No pude consultar el repositorio remoto.",
        }

    rc_pull, _, err_pull = run(
        ["git", "pull", "--ff-only", remote, remote_branch],
        repo_root,
        30.0,
    )
    if rc_pull != 0:
        return 409, {
            "ok": False,
            "error": err_pull.strip() or "No se pudo actualizar automáticamente (requiere merge manual).",
        }

    _, after_out, _ = run(["git", "rev-parse", "HEAD"], repo_root, 5.0)
    after_sha = after_out.strip()

    changed_files: list[str] = []
    updated = bool(before_sha and after_sha and before_sha != after_sha)
    if updated:
        rc_diff, diff_out, _ = run(
            ["git", "diff", "--name-only", before_sha, after_sha],
            repo_root,
            5.0,
        )
        if rc_diff == 0:
            changed_files = [line.strip() for line in diff_out.splitlines() if line.strip()]

    needs_restart = any(p.endswith(".py") for p in changed_files)
    deps_installed = False
    if any(p.endswith("requirements.txt") for p in changed_files):
        req_path = start_dir / "scripts" / "requirements.txt"
        if not req_path.exists():
            alt_req = repo_root / "Prospector" / "scripts" / "requirements.txt"
            if alt_req.exists():
                req_path = alt_req
        if req_path.exists():
            rc_pip, _, _ = run(
                [sys.executable, "-m", "pip", "install", "-q", "-r", str(req_path)],
                start_dir,
                120.0,
            )
            deps_installed = rc_pip == 0

    invalidate_cache()

    return 200, {
        "ok": True,
        "updated": updated,
        "before_sha": before_sha[:7],
        "after_sha": after_sha[:7],
        "changed_files": changed_files,
        "needs_restart": needs_restart,
        "deps_installed": deps_installed,
    }
