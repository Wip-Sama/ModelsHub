"""Server-side SSD archive cache with LRU eviction for immutable datasets, packs, and splits."""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from modelshub.storage.backends import sanitize_remote_path

logger = logging.getLogger(__name__)

SMALL_ARTIFACT_EXTENSIONS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".svg",
    ".gif",
    ".json",
    ".yaml",
    ".yml",
    ".txt",
    ".csv",
    ".tsv",
    ".html",
    ".md",
    ".log",
    ".xml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".py",
    ".sh",
)

SMALL_ARTIFACT_FILENAMES: frozenset[str] = frozenset(
    {
        "mlmodel",
        "registered_model_meta",
        "requirements.txt",
        "conda.yaml",
        "python_env.yaml",
        "meta.yaml",
    }
)


class ArchiveCache:
    """Manages a read/write-through local SSD cache with optional LRU size cap.

    Caches both:
    - Immutable dataset/pack/split archives (``.tar.gz``, ``.tgz``, ``.parquet``)
    - Small MLflow/run viewer artifacts (plots, configs, JSON, CSV, logs <= ``artifact_max_file_bytes``)
    Large binary weights (``.pt``, ``.onnx``, ``.safetensors``, etc.) stay zero-disk streamed.
    """

    def __init__(
        self,
        cache_dir: Path,
        cacheable_prefixes: tuple[str, ...] = ("datasets/", "feature-packs/", "splits/"),
        max_bytes: int | None = None,
        artifact_max_file_bytes: int = 25 * 1024 * 1024,
    ) -> None:
        self.cache_dir = cache_dir.resolve()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cacheable_prefixes = tuple(
            p.strip("/").lower() + "/" for p in cacheable_prefixes if p.strip("/")
        )
        self.max_bytes = int(max_bytes) if (max_bytes is not None and max_bytes > 0) else None
        self.artifact_max_file_bytes = max(0, int(artifact_max_file_bytes))

    def is_archive_cacheable(self, remote_path: str) -> bool:
        """Return True when ``remote_path`` is an immutable dataset/pack archive."""
        lower = remote_path.lower()
        if not lower.endswith((".tar.gz", ".tgz", ".parquet")):
            return False
        if "/batches/" in lower or "/snapshots/" in lower:
            return True
        return lower.startswith(self.cacheable_prefixes)

    def is_small_artifact_cacheable(
        self,
        remote_path: str,
        size_bytes: int | None = None,
    ) -> bool:
        """Return True when ``remote_path`` is a small viewer/metadata artifact (e.g. MLflow plot/YAML)."""
        if self.artifact_max_file_bytes <= 0:
            return False
        if size_bytes is not None and size_bytes > self.artifact_max_file_bytes:
            return False
        lower = remote_path.lower().strip("/")
        basename = lower.rsplit("/", 1)[-1]
        if basename in SMALL_ARTIFACT_FILENAMES:
            return True
        return lower.endswith(SMALL_ARTIFACT_EXTENSIONS)

    def is_cacheable(self, remote_path: str, size_bytes: int | None = None) -> bool:
        """Return True when ``remote_path`` is eligible for local SSD caching."""
        return self.is_archive_cacheable(remote_path) or self.is_small_artifact_cacheable(
            remote_path, size_bytes=size_bytes
        )

    def path_for(self, remote_path: str) -> Path:
        clean = sanitize_remote_path(remote_path)
        full = (self.cache_dir / clean).resolve()
        if not str(full).startswith(str(self.cache_dir)):
            raise ValueError(f"Cache path escape blocked: {remote_path!r}")
        return full

    def get_if_cached(self, remote_path: str) -> Path | None:
        if not self.is_cacheable(remote_path):
            return None
        candidate = self.path_for(remote_path)
        if candidate.is_file():
            try:
                os.utime(candidate, None)
            except OSError:
                pass
            return candidate
        return None

    def stage_temp_path(self, remote_path: str) -> Path:
        dest = self.path_for(remote_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        return dest.with_suffix(dest.suffix + f".{secrets.token_hex(4)}.part")

    def commit(self, tmp_path: Path, remote_path: str) -> Path:
        dest = self.path_for(remote_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp_path, dest)
        logger.info("Cached immutable archive on SSD: %s", remote_path)
        if self.max_bytes is not None:
            self.enforce_limit()
        return dest

    def evict(self, remote_path: str, *, recursive: bool = False) -> None:
        try:
            target = self.path_for(remote_path)
        except ValueError:
            return
        if target.is_file():
            target.unlink(missing_ok=True)
        elif recursive and target.is_dir() and target != self.cache_dir:
            shutil.rmtree(target, ignore_errors=True)

    def enforce_limit(self, *, stale_part_seconds: float = 3600.0) -> dict[str, Any]:
        """Evict least-recently-used archives until total size <= ``max_bytes`` and purge stale ``.part`` files."""
        now = time.time()
        evicted_files = 0
        freed_bytes = 0
        entries: list[tuple[float, int, Path]] = []
        total_bytes = 0

        for p in list(self.cache_dir.rglob("*")):
            if not p.is_file():
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if p.name.endswith(".part"):
                if (now - st.st_mtime) >= stale_part_seconds:
                    try:
                        p.unlink(missing_ok=True)
                        evicted_files += 1
                        freed_bytes += st.st_size
                    except OSError:
                        pass
                continue
            total_bytes += st.st_size
            entries.append((st.st_mtime, st.st_size, p))

        if self.max_bytes is not None and total_bytes > self.max_bytes:
            entries.sort(key=lambda item: item[0])  # Oldest mtime first (LRU)
            for _, sz, path in entries:
                if total_bytes <= self.max_bytes:
                    break
                try:
                    path.unlink(missing_ok=True)
                    total_bytes -= sz
                    freed_bytes += sz
                    evicted_files += 1
                    logger.info("LRU evicted cached archive: %s", path.name)
                except OSError:
                    pass

        return {
            "evicted_files": evicted_files,
            "freed_mb": round(freed_bytes / (1024 * 1024), 2),
            "remaining_mb": round(max(0, total_bytes) / (1024 * 1024), 2),
        }

    def status(self) -> dict[str, Any]:
        files: list[dict[str, Any]] = []
        total_bytes = 0
        for p in sorted(self.cache_dir.rglob("*")):
            if p.is_file() and not p.name.endswith(".part"):
                sz = p.stat().st_size
                total_bytes += sz
                files.append(
                    {
                        "path": p.relative_to(self.cache_dir).as_posix(),
                        "size_mb": round(sz / (1024 * 1024), 2),
                    }
                )
        max_mb = round(self.max_bytes / (1024 * 1024), 2) if self.max_bytes else None
        util_pct = round((total_bytes / self.max_bytes) * 100.0, 1) if self.max_bytes else None
        return {
            "ssd_cache_mb": round(total_bytes / (1024 * 1024), 2),
            "max_cache_mb": max_mb,
            "utilization_pct": util_pct,
            "cached_files": files,
        }

    def clear(self) -> dict[str, Any]:
        deleted_files = 0
        freed_bytes = 0
        for p in list(self.cache_dir.rglob("*")):
            if p.is_file():
                try:
                    freed_bytes += p.stat().st_size
                    p.unlink()
                    deleted_files += 1
                except OSError:
                    pass
        return {
            "ok": True,
            "deleted_files": deleted_files,
            "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        }
