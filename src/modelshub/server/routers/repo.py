"""GitHub repository discovery endpoints (branches, YAML configs & config preview)."""

from __future__ import annotations

import logging
import re
import threading
import time
import urllib.parse
from typing import Any

import httpx
import yaml
from fastapi import APIRouter, Depends, HTTPException, Request

from modelshub.server.auth.deps import AuthContext, get_current_user, get_db, get_settings
from modelshub.server.auth.vault import CredentialVault
from modelshub.server.config import HubSettings
from modelshub.server.db import HubDatabase
from modelshub.storage.backends import sanitize_remote_path

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/repo", tags=["repo"])

_GITHUB_URL_RE = re.compile(
    r"(?:https?://github\.com/|git@github\.com:)([^/\s]+)/([^/\s]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_EXCLUDED_DIR_PREFIXES = (
    ".github/",
    "docker/",
    "deploy/",
    "tests/",
    "node_modules/",
    ".venv/",
    "alembic/",
)
_EXCLUDED_FILENAMES = {
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "pnpm-lock.yaml",
    "conda.yaml",
    "python_env.yaml",
    "mkdocs.yml",
    ".pre-commit-config.yaml",
}
_SUMMARY_KEYS = (
    "model",
    "model_name",
    "architecture",
    "model_family",
    "epochs",
    "max_epochs",
    "batch",
    "batch_size",
    "imgsz",
    "image_size",
    "resolution",
    "lr",
    "lr0",
    "learning_rate",
    "optimizer",
    "dataset",
    "data",
)
_CACHE_TTL_SEC = 60.0
_MAX_PREVIEW_BYTES = 64 * 1024


def parse_github_owner_repo(repo_url: str) -> tuple[str, str] | None:
    """Extract ``(owner, repo)`` from a GitHub HTTPS or SSH URL."""
    match = _GITHUB_URL_RE.match((repo_url or "").strip())
    if not match:
        return None
    return match.group(1), match.group(2)


def infer_model_family(config_path: str) -> str:
    """Infer a friendly model family label from a YAML config path."""
    lower = config_path.lower()
    if "rf_detr" in lower or "rf-detr" in lower or "rfdetr" in lower:
        return "rf-detr"
    if "rt_detr" in lower or "rt-detr" in lower or "rtdetr" in lower:
        return "rt-detr"
    if "yolo" in lower:
        return "yolo"
    if "inpaint" in lower or "repaint" in lower or "lama" in lower:
        return "inpaint"
    if "ocr" in lower or "trocr" in lower or "manga" in lower:
        return "ocr"
    if "detr" in lower:
        return "detr"
    if "seg" in lower:
        return "segmentation"
    return "custom"


def _is_candidate_config(path: str) -> bool:
    lower = path.lower()
    if not lower.endswith((".yaml", ".yml")):
        return False
    if any(lower.startswith(prefix) for prefix in _EXCLUDED_DIR_PREFIXES):
        return False
    basename = lower.rsplit("/", 1)[-1]
    if basename in _EXCLUDED_FILENAMES:
        return False
    return True


def _config_sort_key(path: str) -> tuple[int, str]:
    lower = path.lower()
    if "/configs/" in f"/{lower}":
        return (0, lower)
    if "config" in lower:
        return (1, lower)
    return (2, lower)


def _extract_yaml_summary(parsed: Any) -> dict[str, Any]:
    """Pull common top-level or 1-level-nested hyperparameter keys from parsed YAML."""
    if not isinstance(parsed, dict):
        return {}
    summary: dict[str, Any] = {}
    for key in _SUMMARY_KEYS:
        val = parsed.get(key)
        if isinstance(val, (str, int, float, bool)) and str(val).strip() != "":
            summary[key] = val
    # Also inspect common nested sections like train / model / training / hyperparams
    for section in ("model", "train", "training", "data", "hyperparams"):
        sub = parsed.get(section)
        if isinstance(sub, dict):
            for key in _SUMMARY_KEYS:
                if key in summary:
                    continue
                val = sub.get(key)
                if isinstance(val, (str, int, float, bool)) and str(val).strip() != "":
                    summary[key] = val
    return summary


def _resolve_github_token(
    request: Request,
    user: AuthContext,
    settings: HubSettings,
    db: HubDatabase,
) -> str:
    row = db.fetch_one(
        "SELECT encrypted_payload FROM user_credentials WHERE user_id = ? AND provider = 'github'",
        (user.user_id,),
    )
    if row and row.get("encrypted_payload"):
        vault: CredentialVault = request.app.state.vault
        try:
            payload = vault.decrypt_json(str(row["encrypted_payload"]))
            tok = str(payload.get("secret") or "").strip()
            if tok:
                return tok
        except Exception:
            pass
    return settings.github_token.strip()


def _repo_cache(request: Request) -> tuple[threading.Lock, dict[str, tuple[float, Any]]]:
    lock: threading.Lock | None = getattr(request.app.state, "repo_cache_lock", None)
    store: dict[str, tuple[float, Any]] | None = getattr(request.app.state, "repo_cache", None)
    if lock is None or store is None:
        lock = threading.Lock()
        store = {}
        request.app.state.repo_cache_lock = lock
        request.app.state.repo_cache = store
    return lock, store


def _github_get(
    request: Request,
    url: str,
    *,
    token: str,
    accept: str = "application/vnd.github+json",
) -> httpx.Response:
    headers = {
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ModelsHub-RepoDiscovery",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    transport = getattr(request.app.state, "github_http_transport", None)
    try:
        with httpx.Client(timeout=15.0, transport=transport) as client:
            return client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"GitHub API request failed: {exc}") from exc


@router.get("/branches")
def list_repo_branches(
    request: Request,
    refresh: bool = False,
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    """List Git branches from the configured GitHub repository (cached 60s)."""
    parsed = parse_github_owner_repo(settings.repo_url)
    if not parsed:
        return {
            "repo": settings.repo_url,
            "default_branch": settings.default_branch,
            "branches": [settings.default_branch] if settings.default_branch else [],
            "configured": False,
        }
    owner, repo = parsed
    cache_key = f"branches:{owner}/{repo}"
    lock, store = _repo_cache(request)
    now = time.monotonic()
    if not refresh:
        with lock:
            hit = store.get(cache_key)
            if hit and hit[0] > now:
                return hit[1]

    token = _resolve_github_token(request, user, settings, db)
    resp = _github_get(
        request,
        f"https://api.github.com/repos/{owner}/{repo}/branches?per_page=100",
        token=token,
    )
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"GitHub branches API returned HTTP {resp.status_code}: {resp.text[:200]}",
        )
    raw = resp.json()
    names = [str(item["name"]) for item in raw if isinstance(item, dict) and item.get("name")]
    if settings.default_branch and settings.default_branch in names:
        names.remove(settings.default_branch)
        names.insert(0, settings.default_branch)
    elif settings.default_branch and not names:
        names = [settings.default_branch]

    result = {
        "repo": f"{owner}/{repo}",
        "default_branch": settings.default_branch,
        "branches": names,
        "configured": True,
    }
    with lock:
        store[cache_key] = (now + _CACHE_TTL_SEC, result)
    return result


@router.get("/configs")
def list_repo_configs(
    request: Request,
    branch: str | None = None,
    refresh: bool = False,
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    """List YAML config files on a GitHub branch with inferred model families (cached 60s)."""
    target_branch = (branch or settings.default_branch or "main").strip()
    parsed = parse_github_owner_repo(settings.repo_url)
    if not parsed:
        return {"branch": target_branch, "configs": [], "configured": False}
    owner, repo = parsed
    cache_key = f"configs:{owner}/{repo}:{target_branch}"
    lock, store = _repo_cache(request)
    now = time.monotonic()
    if not refresh:
        with lock:
            hit = store.get(cache_key)
            if hit and hit[0] > now:
                return hit[1]

    token = _resolve_github_token(request, user, settings, db)
    ref_enc = urllib.parse.quote(target_branch, safe="")
    resp = _github_get(
        request,
        f"https://api.github.com/repos/{owner}/{repo}/git/trees/{ref_enc}?recursive=1",
        token=token,
    )
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail=f"Branch '{target_branch}' not found in {owner}/{repo}.")
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"GitHub tree API returned HTTP {resp.status_code}: {resp.text[:200]}",
        )
    tree = resp.json().get("tree", [])
    paths = [
        str(item["path"])
        for item in tree
        if isinstance(item, dict) and item.get("type") == "blob" and _is_candidate_config(str(item.get("path") or ""))
    ]
    paths.sort(key=_config_sort_key)
    configs = [
        {
            "path": p,
            "group": p.rsplit("/", 1)[0] if "/" in p else "root",
            "model_family": infer_model_family(p),
        }
        for p in paths
    ]
    result = {
        "repo": f"{owner}/{repo}",
        "branch": target_branch,
        "configs": configs,
        "configured": True,
    }
    with lock:
        store[cache_key] = (now + _CACHE_TTL_SEC, result)
    return result


@router.get("/config-preview")
def preview_repo_config(
    request: Request,
    path: str,
    branch: str | None = None,
    settings: HubSettings = Depends(get_settings),
    db: HubDatabase = Depends(get_db),
    user: AuthContext = Depends(get_current_user),
) -> dict[str, Any]:
    """Fetch and summarize a YAML config file from the configured GitHub repository."""
    try:
        clean_path = sanitize_remote_path(path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not clean_path.lower().endswith((".yaml", ".yml")):
        raise HTTPException(status_code=400, detail="Only .yaml / .yml config files can be previewed.")

    target_branch = (branch or settings.default_branch or "main").strip()
    parsed = parse_github_owner_repo(settings.repo_url)
    if not parsed:
        raise HTTPException(status_code=404, detail="GitHub REPO_URL is not configured.")
    owner, repo = parsed

    cache_key = f"preview:{owner}/{repo}:{target_branch}:{clean_path}"
    lock, store = _repo_cache(request)
    now = time.monotonic()
    with lock:
        hit = store.get(cache_key)
        if hit and hit[0] > now:
            return hit[1]

    token = _resolve_github_token(request, user, settings, db)
    path_enc = urllib.parse.quote(clean_path, safe="/")
    ref_enc = urllib.parse.quote(target_branch, safe="")
    resp = _github_get(
        request,
        f"https://api.github.com/repos/{owner}/{repo}/contents/{path_enc}?ref={ref_enc}",
        token=token,
        accept="application/vnd.github.raw+json",
    )
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail=f"Config '{clean_path}' not found on branch '{target_branch}'.")
    if resp.status_code >= 400:
        raise HTTPException(
            status_code=502,
            detail=f"GitHub contents API returned HTTP {resp.status_code}",
        )
    raw_text = resp.content[:_MAX_PREVIEW_BYTES].decode("utf-8", errors="replace")
    summary: dict[str, Any] = {}
    try:
        parsed_yaml = yaml.safe_load(raw_text)
        summary = _extract_yaml_summary(parsed_yaml)
    except yaml.YAMLError as exc:
        logger.debug("YAML preview parse warning for %s: %s", clean_path, exc)

    result = {
        "path": clean_path,
        "branch": target_branch,
        "model_family": infer_model_family(clean_path),
        "summary": summary,
        "raw_preview": "\n".join(raw_text.splitlines()[:40]),
    }
    with lock:
        store[cache_key] = (now + _CACHE_TTL_SEC, result)
    return result
