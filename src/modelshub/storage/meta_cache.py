"""Thread-safe in-memory TTL cache for storage directory listings and file sizes."""

from __future__ import annotations

import copy
import posixpath
import threading
import time
from typing import Any


class StorageMetadataCache:
    """Short-TTL write-through cache for ``list_entries``, ``list_files``, and ``get_size``.

    Drastically reduces FTPS roundtrips when MLflow or the Storage Browser explores
    nested artifact trees, while immediately invalidating affected keys on PUT/DELETE.
    """

    def __init__(self, ttl_seconds: float = 45.0, max_entries: int = 4096) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.max_entries = max(64, int(max_entries))
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._files: dict[str, tuple[float, list[str]]] = {}
        self._sizes: dict[str, tuple[float, int]] = {}

    @property
    def enabled(self) -> bool:
        return self.ttl_seconds > 0.0

    @staticmethod
    def _norm_dir(remote_dir: str) -> str:
        return remote_dir.strip("/")

    @staticmethod
    def _norm_path(remote_path: str) -> str:
        return remote_path.strip("/")

    def _evict_if_needed(self, store: dict[str, tuple[float, Any]]) -> None:
        if len(store) <= self.max_entries:
            return
        now = time.monotonic()
        expired = [k for k, (exp, _) in store.items() if exp <= now]
        for k in expired:
            store.pop(k, None)
        if len(store) > self.max_entries:
            # Drop oldest 25%
            by_exp = sorted(store.items(), key=lambda item: item[1][0])
            drop_count = max(1, len(store) // 4)
            for k, _ in by_exp[:drop_count]:
                store.pop(k, None)

    def get_entries(self, remote_dir: str) -> list[dict[str, Any]] | None:
        if not self.enabled:
            return None
        key = self._norm_dir(remote_dir)
        now = time.monotonic()
        with self._lock:
            item = self._entries.get(key)
            if item is None or item[0] <= now:
                self._entries.pop(key, None)
                return None
            return copy.deepcopy(item[1])

    def set_entries(self, remote_dir: str, entries: list[dict[str, Any]]) -> None:
        if not self.enabled:
            return
        key = self._norm_dir(remote_dir)
        exp = time.monotonic() + self.ttl_seconds
        with self._lock:
            self._entries[key] = (exp, copy.deepcopy(entries))
            self._evict_if_needed(self._entries)

    def get_files(self, remote_dir: str) -> list[str] | None:
        if not self.enabled:
            return None
        key = self._norm_dir(remote_dir)
        now = time.monotonic()
        with self._lock:
            item = self._files.get(key)
            if item is None or item[0] <= now:
                self._files.pop(key, None)
                return None
            return list(item[1])

    def set_files(self, remote_dir: str, files: list[str]) -> None:
        if not self.enabled:
            return
        key = self._norm_dir(remote_dir)
        exp = time.monotonic() + self.ttl_seconds
        with self._lock:
            self._files[key] = (exp, list(files))
            self._evict_if_needed(self._files)

    def get_size(self, remote_path: str) -> int | None:
        if not self.enabled:
            return None
        key = self._norm_path(remote_path)
        now = time.monotonic()
        with self._lock:
            item = self._sizes.get(key)
            if item is None or item[0] <= now:
                self._sizes.pop(key, None)
                return None
            return item[1]

    def set_size(self, remote_path: str, size: int) -> None:
        if not self.enabled or size < 0:
            return
        key = self._norm_path(remote_path)
        exp = time.monotonic() + self.ttl_seconds
        with self._lock:
            self._sizes[key] = (exp, int(size))
            self._evict_if_needed(self._sizes)

    def invalidate_path(self, remote_path: str, *, recursive: bool = False) -> None:
        """Invalidate cached size and parent directory listings after a write or delete."""
        key = self._norm_path(remote_path)
        parent = posixpath.dirname(key) if "/" in key else ""
        with self._lock:
            self._sizes.pop(key, None)
            self._entries.pop(parent, None)
            self._files.pop(parent, None)
            self._entries.pop(key, None)
            self._files.pop(key, None)
            # Also invalidate ancestor dirs when nested subdirs may have been created
            anc = parent
            while anc:
                anc_parent = posixpath.dirname(anc) if "/" in anc else ""
                self._entries.pop(anc_parent, None)
                self._files.pop(anc_parent, None)
                anc = anc_parent
            if recursive and key:
                prefix = key + "/"
                for store in (self._entries, self._files, self._sizes):
                    for k in [k for k in store if k == key or k.startswith(prefix)]:
                        store.pop(k, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._files.clear()
            self._sizes.clear()
