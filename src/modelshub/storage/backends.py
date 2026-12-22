"""Unified storage backends: Generic FTP/FTPS (Aruba compatible), Public HTTPS direct reads, Hub HTTPS bridge, and LocalDir."""

from __future__ import annotations

import ftplib
import hashlib
import http.client
import io
import json
import logging
import os
import posixpath
import queue
import shutil
import socket
import threading
import time
import urllib.parse
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from modelshub.storage.streaming import ProgressFileReader, create_byte_progress

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024  # 1 MiB streaming chunks
RANGE_CHUNK_SIZE = 16 * 1024 * 1024  # 16 MiB bounded HTTP Range windows
MIN_RANGE_CHUNK_SIZE = 2 * 1024 * 1024  # 2 MiB floor when adapting to flaky links
READ_STREAM_CHUNK_SIZE = 256 * 1024  # 256 KiB socket reads (keeps slow streams alive)


def normalize_posix_path(raw_path: str) -> str:
    """Normalize Windows/POSIX path separators to forward slashes for Linux cloud runners."""
    cleaned = str(raw_path or "").strip().replace("\\", "/")
    if not cleaned:
        return cleaned
    is_abs = cleaned.startswith("/")
    norm = posixpath.normpath(cleaned)
    if norm == ".":
        return ""
    if not is_abs:
        while norm.startswith("./"):
            norm = norm[2:]
    return norm


def sanitize_remote_path(remote_path: str) -> str:
    """Validate and normalize a relative POSIX storage key, blocking path traversal."""
    if not remote_path or "\x00" in remote_path:
        raise ValueError(f"Invalid storage path: {remote_path!r}")
    normalized = remote_path.replace("\\", "/").strip("/")
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        raise ValueError(f"Unsafe storage path rejected: {remote_path!r}")
    return "/".join(parts)


def sha256_file(path: str | Path) -> str:
    """Compute the SHA-256 hex digest of a local file using streaming reads."""
    digest = hashlib.sha256()
    with open(path, "rb") as fp:
        while chunk := fp.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def build_public_url(public_base_url: str, remote_path: str) -> str:
    """Build a direct HTTPS URL for ``remote_path`` when ``public_base_url`` is configured."""
    base = public_base_url.strip().rstrip("/")
    if not base:
        return ""
    clean = sanitize_remote_path(remote_path)
    quoted = urllib.parse.quote(clean, safe="/")
    return f"{base}/{quoted}"


def _verify_digest_if_given(path: Path, expected_sha256: str | None, label: str) -> None:
    if not expected_sha256:
        return
    actual = sha256_file(path)
    if actual.lower() != expected_sha256.strip().lower():
        raise ValueError(
            f"SHA-256 mismatch for {label}: expected {expected_sha256}, got {actual}"
        )


def _extract_http_detail(resp: httpx.Response) -> str:
    detail = resp.text[:400]
    try:
        parsed = resp.json()
        if isinstance(parsed, dict) and "detail" in parsed:
            detail = str(parsed["detail"])
    except ValueError:
        pass
    return detail


class StorageBackend(ABC):
    """Abstract storage interface shared by FTP/FTPS, Hub HTTPS Bridge, and LocalDir."""

    @abstractmethod
    def upload_file(self, local_path: str | Path, remote_path: str) -> str:
        """Upload a local file to ``remote_path`` and return the normalized remote path."""

    @abstractmethod
    def download_file(
        self,
        remote_path: str,
        local_path: str | Path,
        *,
        expected_sha256: str | None = None,
    ) -> Path:
        """Download ``remote_path`` to ``local_path`` and optionally verify SHA-256."""

    @abstractmethod
    def upload_bytes(self, data: bytes, remote_path: str) -> str:
        """Upload raw bytes to ``remote_path``."""

    @abstractmethod
    def download_bytes(self, remote_path: str) -> bytes:
        """Download ``remote_path`` into memory."""

    @abstractmethod
    def exists(self, remote_path: str) -> bool:
        """Return True if ``remote_path`` exists in storage."""

    @abstractmethod
    def list_files(self, remote_dir: str) -> list[str]:
        """List filenames inside ``remote_dir``."""

    def delete_file(self, remote_path: str) -> bool:
        """Delete ``remote_path`` if it exists. Return True if deleted."""
        raise NotImplementedError

    def delete_recursive(self, remote_path: str) -> bool:
        """Delete a file or directory tree at ``remote_path``. Return True if anything was deleted."""
        return self.delete_file(remote_path)

    def get_size(self, remote_path: str) -> int | None:
        """Return byte size of ``remote_path`` if available, else ``None``."""
        return None

    def list_entries(self, remote_dir: str) -> list[dict[str, Any]]:
        """List files and subdirectories inside ``remote_dir`` with ``name``, ``is_dir``, ``size``."""
        return [
            {"name": name, "is_dir": False, "size": None}
            for name in self.list_files(remote_dir)
        ]

    def upload_stream(self, stream: Any, remote_path: str) -> str:
        """Stream bytes from a binary file-like object directly to ``remote_path``."""
        chunks: list[bytes] = []
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            chunks.append(chunk)
        return self.upload_bytes(b"".join(chunks), remote_path)

    def ensure_dir(self, remote_dir: str) -> None:
        """Ensure ``remote_dir`` exists on the storage backend (no-op if unsupported)."""
        return None

    def list_root_entries(self) -> list[str]:
        """List top-level entries at the storage root (for diagnostics)."""
        return []

    def stream_download(self, remote_path: str) -> Iterator[bytes]:
        """Yield chunks of ``remote_path`` (default buffered fallback)."""
        yield self.download_bytes(remote_path)


class LocalDirBackend(StorageBackend):
    """Local filesystem storage backend used for tests and server-side local staging."""

    def __init__(self, root_dir: str | Path) -> None:
        self.root = Path(root_dir).resolve()
        self.base_dir = str(self.root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _resolve(self, remote_path: str) -> Path:
        clean = sanitize_remote_path(remote_path)
        full = (self.root / clean).resolve()
        if not str(full).startswith(str(self.root)):
            raise ValueError(f"Path escape detected: {remote_path!r}")
        return full

    def ensure_dir(self, remote_dir: str) -> None:
        target = self._resolve(remote_dir)
        target.mkdir(parents=True, exist_ok=True)

    def upload_file(self, local_path: str | Path, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        dest = self._resolve(clean)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        shutil.copy2(local_path, tmp)
        os.replace(tmp, dest)
        return clean

    def download_file(
        self,
        remote_path: str,
        local_path: str | Path,
        *,
        expected_sha256: str | None = None,
    ) -> Path:
        src = self._resolve(remote_path)
        if not src.is_file():
            raise FileNotFoundError(f"Remote file not found: {remote_path}")
        dest = Path(local_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            shutil.copy2(src, tmp)
            _verify_digest_if_given(tmp, expected_sha256, remote_path)
            os.replace(tmp, dest)
            return dest
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def upload_bytes(self, data: bytes, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        dest = self._resolve(clean)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        return clean

    def download_bytes(self, remote_path: str) -> bytes:
        src = self._resolve(remote_path)
        if not src.is_file():
            raise FileNotFoundError(f"Remote file not found: {remote_path}")
        return src.read_bytes()

    def exists(self, remote_path: str) -> bool:
        return self._resolve(remote_path).is_file()

    def get_size(self, remote_path: str) -> int | None:
        target = self._resolve(remote_path)
        return target.stat().st_size if target.is_file() else None

    def list_files(self, remote_dir: str) -> list[str]:
        target = self._resolve(remote_dir)
        if not target.is_dir():
            return []
        return sorted(p.name for p in target.iterdir() if p.is_file())

    def list_entries(self, remote_dir: str) -> list[dict[str, Any]]:
        target = self._resolve(remote_dir) if remote_dir else self.root
        if not target.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for p in sorted(target.iterdir(), key=lambda item: item.name):
            if p.is_dir():
                entries.append({"name": p.name, "is_dir": True, "size": None})
            elif p.is_file():
                entries.append({"name": p.name, "is_dir": False, "size": p.stat().st_size})
        return entries

    def upload_stream(self, stream: Any, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        dest = self._resolve(clean)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            with open(tmp, "wb") as out:
                while True:
                    chunk = stream.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    out.write(chunk)
            os.replace(tmp, dest)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return clean

    def stream_download(self, remote_path: str) -> Iterator[bytes]:
        src = self._resolve(remote_path)
        if not src.is_file():
            raise FileNotFoundError(f"Remote file not found: {remote_path}")
        with open(src, "rb") as fp:
            while chunk := fp.read(CHUNK_SIZE):
                yield chunk

    def delete_file(self, remote_path: str) -> bool:
        target = self._resolve(remote_path)
        if target.is_file():
            target.unlink()
            return True
        return False

    def delete_recursive(self, remote_path: str) -> bool:
        target = self._resolve(remote_path)
        if target.is_file():
            target.unlink()
            return True
        if target.is_dir() and target != self.root:
            shutil.rmtree(target)
            return True
        return False

    def list_root_entries(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir())


class FTPStorageBackend(StorageBackend):
    """Generic FTPS/FTP storage backend (Aruba compatible) with passive mode and atomic ``.part`` uploads."""

    def __init__(
        self,
        host: str,
        user: str,
        password: str,
        port: int = 21,
        base_dir: str = "/modelshub",
        use_tls: bool = True,
        timeout: float = 60.0,
        pool_size: int = 4,
        pool_idle_ttl: float = 60.0,
    ) -> None:
        self.host = host
        self.user = user
        self.password = password
        self.port = int(port)
        self.base_dir = "/" + base_dir.strip("/") if base_dir.strip("/") else ""
        self.use_tls = bool(use_tls)
        self.timeout = float(timeout)
        self.pool_size = max(0, int(pool_size))
        self.pool_idle_ttl = max(5.0, float(pool_idle_ttl))
        self._pool: queue.LifoQueue[tuple[ftplib.FTP, float]] = queue.LifoQueue(
            maxsize=max(1, self.pool_size)
        )

    @classmethod
    def from_env(cls) -> FTPStorageBackend:
        """Construct an FTPStorageBackend from ``FTP_*`` (or legacy ``ARUBA_FTP_*``) environment variables."""
        host = (os.environ.get("FTP_HOST") or os.environ.get("ARUBA_FTP_HOST") or "").strip()
        user = (os.environ.get("FTP_USER") or os.environ.get("ARUBA_FTP_USER") or "").strip()
        password = (os.environ.get("FTP_PASS") or os.environ.get("ARUBA_FTP_PASS") or "").strip()
        if not (host and user and password):
            raise RuntimeError(
                "Missing FTP configuration: set FTP_HOST, FTP_USER, and FTP_PASS "
                "(or legacy ARUBA_FTP_HOST, ARUBA_FTP_USER, ARUBA_FTP_PASS)."
            )
        port = int(os.environ.get("FTP_PORT") or os.environ.get("ARUBA_FTP_PORT") or "21")
        base_dir = (
            os.environ.get("FTP_BASE_DIR")
            or os.environ.get("ARUBA_FTP_BASE_DIR")
            or "/modelshub"
        )
        raw_tls = (
            os.environ.get("FTP_TLS")
            or os.environ.get("ARUBA_FTP_TLS")
            or "true"
        )
        use_tls = raw_tls.strip().lower() not in ("0", "false", "no")
        return cls(
            host=host,
            user=user,
            password=password,
            port=port,
            base_dir=base_dir,
            use_tls=use_tls,
        )

    def _resolve_connect_host(self) -> str:
        """Prefer IPv4 resolution to avoid slow or failing AAAA lookups on IPv4-only FTP hosts."""
        try:
            infos = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
            if infos:
                return str(infos[0][4][0])
        except OSError:
            pass
        return self.host

    def _connect(self) -> ftplib.FTP:
        connect_host = self._resolve_connect_host()
        ftp: ftplib.FTP
        if self.use_tls:
            ftp_tls = ftplib.FTP_TLS(timeout=self.timeout)
            ftp_tls.connect(connect_host, self.port, timeout=self.timeout)
            # Restore original hostname so TLS SNI and certificate verification match the hostname
            ftp_tls.host = self.host
            ftp_tls.login(self.user, self.password)
            ftp_tls.prot_p()
            ftp = ftp_tls
        else:
            ftp = ftplib.FTP(timeout=self.timeout)
            ftp.connect(connect_host, self.port, timeout=self.timeout)
            ftp.host = self.host
            ftp.login(self.user, self.password)
        ftp.set_pasv(True)
        return ftp

    @staticmethod
    def _safe_close(ftp: ftplib.FTP) -> None:
        try:
            ftp.quit()
        except Exception:
            try:
                ftp.close()
            except Exception:
                pass

    def close_pool(self) -> None:
        """Close all idle pooled FTPS connections."""
        while True:
            try:
                ftp, _ = self._pool.get_nowait()
            except queue.Empty:
                break
            self._safe_close(ftp)

    def _checkout_ftp(self) -> ftplib.FTP:
        """Borrow a healthy idle FTPS connection from the pool or open a new one."""
        now = time.monotonic()
        while self.pool_size > 0:
            try:
                ftp, returned_at = self._pool.get_nowait()
            except queue.Empty:
                break
            if (now - returned_at) > self.pool_idle_ttl:
                self._safe_close(ftp)
                continue
            try:
                ftp.voidcmd("NOOP")
                ftp.cwd("/")
                return ftp
            except Exception:
                self._safe_close(ftp)
        return self._connect()

    def _release_ftp(self, ftp: ftplib.FTP) -> None:
        """Return a healthy FTPS connection to the pool (or close if pool is full)."""
        if self.pool_size <= 0:
            self._safe_close(ftp)
            return
        try:
            self._pool.put_nowait((ftp, time.monotonic()))
        except queue.Full:
            self._safe_close(ftp)

    @contextmanager
    def _borrow_ftp(self) -> Iterator[ftplib.FTP]:
        ftp = self._checkout_ftp()
        healthy = False
        try:
            yield ftp
            healthy = True
        finally:
            if healthy:
                self._release_ftp(ftp)
            else:
                self._safe_close(ftp)

    def _run_read_with_retry(self, fn: Callable[[ftplib.FTP], Any]) -> Any:
        """Execute an idempotent read/list/stat operation on a pooled connection with 1x retry."""
        for attempt in range(2):
            try:
                with self._borrow_ftp() as ftp:
                    return fn(ftp)
            except (EOFError, OSError, ftplib.error_temp):
                if attempt == 1:
                    raise
                continue
        raise RuntimeError("Unreachable FTP retry state")

    def _full_path(self, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        return posixpath.join(self.base_dir, clean) if self.base_dir else clean

    def _chdir_or_create(self, ftp: ftplib.FTP, full_dir: str) -> None:
        """Navigate into ``full_dir``, creating missing directories step-by-step."""
        if full_dir.startswith("/"):
            try:
                ftp.cwd("/")
            except ftplib.error_perm:
                pass
        parts = [p for p in full_dir.split("/") if p]
        traversed = ""
        for part in parts:
            traversed = f"{traversed}/{part}"
            try:
                ftp.cwd(part)
            except ftplib.error_perm:
                try:
                    ftp.mkd(part)
                    ftp.cwd(part)
                except ftplib.error_perm as exc:
                    available = ""
                    try:
                        entries = ftp.nlst()
                        available = f" Available entries in '{ftp.pwd()}': {entries[:15]}"
                    except Exception:
                        pass
                    raise RuntimeError(
                        f"FTP could not enter or create directory '{traversed}' "
                        f"(check FTP_BASE_DIR): {exc}.{available}"
                    ) from exc

    def ensure_dir(self, remote_dir: str) -> None:
        full = self._full_path(remote_dir)
        with self._borrow_ftp() as ftp:
            self._chdir_or_create(ftp, full)

    def upload_file(self, local_path: str | Path, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        full = self._full_path(clean)
        parent = posixpath.dirname(full)
        basename = posixpath.basename(full)
        tmp_name = f"{basename}.part"
        file_size = os.path.getsize(local_path)

        with self._borrow_ftp() as ftp:
            try:
                self._chdir_or_create(ftp, parent)
                progress, desc, total = create_byte_progress(
                    f"Uploading {os.path.basename(str(local_path))} (FTP)",
                    file_size,
                )
                with open(local_path, "rb") as fp:
                    if progress is not None:
                        with progress:
                            task_id = progress.add_task(desc, total=total)
                            reader = ProgressFileReader(
                                fp, lambda n: progress.update(task_id, advance=n)
                            )
                            ftp.storbinary(f"STOR {tmp_name}", reader, blocksize=CHUNK_SIZE)
                    else:
                        ftp.storbinary(f"STOR {tmp_name}", fp, blocksize=CHUNK_SIZE)
                try:
                    ftp.delete(basename)
                except ftplib.error_perm:
                    pass
                ftp.rename(tmp_name, basename)
                logger.info("Uploaded '%s' to FTP: %s", local_path, full)
                return clean
            except Exception:
                try:
                    ftp.delete(tmp_name)
                except Exception:
                    pass
                raise

    def download_file(
        self,
        remote_path: str,
        local_path: str | Path,
        *,
        expected_sha256: str | None = None,
    ) -> Path:
        full = self._full_path(remote_path)
        dest = Path(local_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")

        with self._borrow_ftp() as ftp:
            try:
                with open(tmp, "wb") as fp:
                    ftp.retrbinary(f"RETR {full}", fp.write, blocksize=CHUNK_SIZE)
                _verify_digest_if_given(tmp, expected_sha256, remote_path)
                os.replace(tmp, dest)
                logger.info("Downloaded FTP '%s' to '%s'", full, dest)
                return dest
            except ftplib.error_perm as exc:
                tmp.unlink(missing_ok=True)
                raise FileNotFoundError(f"FTP file not found: {full}") from exc
            except Exception:
                tmp.unlink(missing_ok=True)
                raise

    def upload_bytes(self, data: bytes, remote_path: str) -> str:
        return self.upload_stream(io.BytesIO(data), remote_path)

    def upload_stream(self, stream: Any, remote_path: str) -> str:
        """Stream a binary file-like object directly to FTP (zero local temp disk)."""
        clean = sanitize_remote_path(remote_path)
        full = self._full_path(clean)
        parent = posixpath.dirname(full)
        basename = posixpath.basename(full)
        tmp_name = f"{basename}.part"

        with self._borrow_ftp() as ftp:
            try:
                self._chdir_or_create(ftp, parent)
                ftp.storbinary(f"STOR {tmp_name}", stream, blocksize=CHUNK_SIZE)
                try:
                    ftp.delete(basename)
                except ftplib.error_perm:
                    pass
                ftp.rename(tmp_name, basename)
                return clean
            except Exception:
                try:
                    ftp.delete(tmp_name)
                except Exception:
                    pass
                raise

    def download_bytes(self, remote_path: str) -> bytes:
        full = self._full_path(remote_path)

        def _op(ftp: ftplib.FTP) -> bytes:
            buf = io.BytesIO()
            try:
                ftp.retrbinary(f"RETR {full}", buf.write, blocksize=CHUNK_SIZE)
                return buf.getvalue()
            except ftplib.error_perm as exc:
                raise FileNotFoundError(f"FTP file not found: {full}") from exc

        return self._run_read_with_retry(_op)

    def exists(self, remote_path: str) -> bool:
        return self.get_size(remote_path) is not None

    def get_size(self, remote_path: str) -> int | None:
        full = self._full_path(remote_path)

        def _op(ftp: ftplib.FTP) -> int | None:
            try:
                size = ftp.size(full)
                return int(size) if size is not None else None
            except ftplib.error_perm:
                return None

        return self._run_read_with_retry(_op)

    def list_files(self, remote_dir: str) -> list[str]:
        full = self._full_path(remote_dir)

        def _op(ftp: ftplib.FTP) -> list[str]:
            try:
                entries = ftp.nlst(full)
                return sorted(
                    posixpath.basename(e)
                    for e in entries
                    if e and not e.endswith(("/.", "/.."))
                )
            except ftplib.error_perm:
                return []

        return self._run_read_with_retry(_op)

    def list_entries(self, remote_dir: str) -> list[dict[str, Any]]:
        """List files and subdirectories on FTP with ``name``, ``is_dir``, and ``size``."""
        full = self._full_path(remote_dir) if remote_dir else self.base_dir

        def _op(ftp: ftplib.FTP) -> list[dict[str, Any]]:
            results: list[dict[str, Any]] = []
            try:
                for name, facts in ftp.mlsd(full):
                    if name in (".", ".."):
                        continue
                    ftype = str(facts.get("type", "")).lower()
                    if ftype in ("cdir", "pdir"):
                        continue
                    is_dir = ftype == "dir"
                    raw_size = facts.get("size")
                    size = (
                        int(raw_size)
                        if (not is_dir and raw_size is not None and str(raw_size).isdigit())
                        else None
                    )
                    results.append({"name": name, "is_dir": is_dir, "size": size})
                results.sort(key=lambda item: item["name"])
                return results
            except ftplib.error_perm:
                pass

            try:
                names = ftp.nlst(full)
            except ftplib.error_perm:
                return []
            for entry in sorted(names):
                base = posixpath.basename(entry)
                if not base or base in (".", ".."):
                    continue
                child_full = posixpath.join(full, base)
                try:
                    sz = ftp.size(child_full)
                    results.append(
                        {
                            "name": base,
                            "is_dir": False,
                            "size": int(sz) if sz is not None else None,
                        }
                    )
                except ftplib.error_perm:
                    results.append({"name": base, "is_dir": True, "size": None})
            return results

        return self._run_read_with_retry(_op)

    def delete_file(self, remote_path: str) -> bool:
        full = self._full_path(remote_path)
        with self._borrow_ftp() as ftp:
            try:
                ftp.delete(full)
                return True
            except ftplib.error_perm:
                return False

    def _delete_tree_on_ftp(self, ftp: ftplib.FTP, full_path: str) -> bool:
        try:
            ftp.delete(full_path)
            return True
        except ftplib.error_perm:
            pass

        deleted_any = False
        try:
            children = ftp.nlst(full_path)
        except ftplib.error_perm:
            return False

        for child in children:
            base = posixpath.basename(child)
            if not base or base in (".", ".."):
                continue
            child_full = posixpath.join(full_path, base)
            if self._delete_tree_on_ftp(ftp, child_full):
                deleted_any = True

        try:
            ftp.rmd(full_path)
            return True
        except ftplib.error_perm:
            return deleted_any

    def delete_recursive(self, remote_path: str) -> bool:
        full = self._full_path(remote_path)
        with self._borrow_ftp() as ftp:
            return self._delete_tree_on_ftp(ftp, full)

    def list_root_entries(self) -> list[str]:
        def _op(ftp: ftplib.FTP) -> list[str]:
            try:
                return sorted(e for e in ftp.nlst() if e and e not in (".", ".."))
            except ftplib.error_perm:
                return []

        return self._run_read_with_retry(_op)

    def stream_download(self, remote_path: str) -> Iterator[bytes]:
        """Stream ``remote_path`` from FTP chunk-by-chunk so HTTP clients receive bytes immediately."""
        full = self._full_path(remote_path)
        chunk_queue: queue.Queue[bytes | Exception | None] = queue.Queue(maxsize=8)

        def _worker() -> None:
            try:
                with self._borrow_ftp() as ftp:
                    try:
                        ftp.retrbinary(f"RETR {full}", chunk_queue.put, blocksize=CHUNK_SIZE)
                        chunk_queue.put(None)
                    except ftplib.error_perm:
                        chunk_queue.put(FileNotFoundError(f"FTP file not found: {full}"))
            except Exception as exc:
                chunk_queue.put(exc)

        thread = threading.Thread(target=_worker, name="ftp-stream-dl", daemon=True)
        thread.start()

        while True:
            item = chunk_queue.get()
            if item is None:
                break
            if isinstance(item, Exception):
                raise item
            yield item
        thread.join(timeout=2.0)


# Backward-compatible alias for Aruba deployments
ArubaFTPBackend = FTPStorageBackend


class HubHTTPSBackend(StorageBackend):
    """Storage client using optional Public HTTPS direct reads and Hub HTTPS bridge (Range + streaming)."""

    def __init__(
        self,
        hub_url: str,
        api_token: str,
        public_base_url: str = "",
        timeout: float = 300.0,
        *,
        range_chunk_size: int = RANGE_CHUNK_SIZE,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.hub_url = hub_url.rstrip("/")
        self.api_token = api_token
        self.public_base_url = public_base_url.rstrip("/")
        self.timeout = float(timeout)
        self.range_chunk_size = max(1024, int(range_chunk_size))
        self._http_client = http_client

    @classmethod
    def from_env(cls) -> HubHTTPSBackend:
        """Construct a HubHTTPSBackend from ``HUB_URL`` and ``HUB_JOB_TOKEN`` / ``HUB_SERVICE_TOKEN`` / ``HUB_API_TOKEN``."""
        url = (os.environ.get("HUB_URL") or os.environ.get("HUB_PUBLIC_URL") or "").strip()
        token = (
            os.environ.get("HUB_JOB_TOKEN")
            or os.environ.get("HUB_SERVICE_TOKEN")
            or os.environ.get("HUB_API_TOKEN")
            or ""
        ).strip()
        public_base = (
            os.environ.get("STORAGE_PUBLIC_BASE_URL")
            or os.environ.get("ARUBA_PUBLIC_BASE_URL")
            or ""
        ).strip()
        if not (url and token):
            raise RuntimeError(
                "Missing Hub HTTPS configuration: set HUB_URL and HUB_API_TOKEN (or HUB_SERVICE_TOKEN / HUB_JOB_TOKEN)."
            )
        return cls(hub_url=url, api_token=token, public_base_url=public_base)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        hdrs = {"Authorization": f"Bearer {self.api_token}"}
        if extra:
            hdrs.update(extra)
        return hdrs

    def _file_url(self, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        quoted = urllib.parse.quote(clean, safe="/")
        return f"{self.hub_url}/api/storage/file/{quoted}"

    def _get_client(self, timeout: httpx.Timeout | float | None = None) -> tuple[httpx.Client, bool]:
        if self._http_client is not None:
            return self._http_client, False
        effective = timeout if timeout is not None else self.timeout
        return httpx.Client(timeout=effective, follow_redirects=True), True

    def _try_direct_public_download(
        self,
        remote_path: str,
        tmp_path: Path,
        expected_sha256: str | None,
    ) -> bool:
        public_url = build_public_url(self.public_base_url, remote_path)
        if not public_url:
            return False
        client, owns = self._get_client()
        try:
            with client.stream("GET", public_url) as resp:
                if resp.status_code != 200:
                    logger.info(
                        "Public URL download returned HTTP %s for '%s'; falling back to Hub bridge.",
                        resp.status_code,
                        remote_path,
                    )
                    return False
                with open(tmp_path, "wb") as out:
                    for chunk in resp.iter_bytes(chunk_size=READ_STREAM_CHUNK_SIZE):
                        if chunk:
                            out.write(chunk)
            _verify_digest_if_given(tmp_path, expected_sha256, public_url)
            logger.info("Downloaded '%s' directly from Public HTTPS URL.", remote_path)
            return True
        except ValueError as exc:
            logger.warning(
                "SHA-256 check failed on public URL for '%s': %s; falling back to Hub.",
                remote_path,
                exc,
            )
            tmp_path.unlink(missing_ok=True)
            return False
        except httpx.HTTPError as exc:
            logger.warning(
                "Public URL fetch failed for '%s': %s; falling back to Hub.",
                remote_path,
                exc,
            )
            tmp_path.unlink(missing_ok=True)
            return False
        finally:
            if owns:
                client.close()

    def upload_file(self, local_path: str | Path, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        url = self._file_url(clean)
        file_size = os.path.getsize(local_path)
        progress, desc, total = create_byte_progress(
            f"Uploading {os.path.basename(str(local_path))} (Hub HTTPS)",
            file_size,
        )

        def _iter_chunks(on_bytes: Callable[[int], None] | None) -> Iterator[bytes]:
            with open(local_path, "rb") as fp:
                while chunk := fp.read(CHUNK_SIZE):
                    if on_bytes:
                        on_bytes(len(chunk))
                    yield chunk

        headers = self._headers(
            {
                "Content-Type": "application/octet-stream",
                "Content-Length": str(file_size),
            }
        )
        client, owns = self._get_client()
        try:
            if progress is not None:
                with progress:
                    task_id = progress.add_task(desc, total=total)
                    resp = client.put(
                        url,
                        content=_iter_chunks(lambda n: progress.update(task_id, advance=n)),
                        headers=headers,
                    )
            else:
                resp = client.put(url, content=_iter_chunks(None), headers=headers)
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"HTTP {resp.status_code} ({resp.reason_phrase}) for {url} — "
                    f"Server detail: {_extract_http_detail(resp)}"
                )
            logger.info("Uploaded '%s' via Hub HTTPS: %s", local_path, clean)
            return clean
        finally:
            if owns:
                client.close()

    def _download_resumable(
        self,
        url: str,
        remote_path: str,
        tmp: Path,
        *,
        max_consecutive_stalls: int = 5,
        max_total_retries: int = 50,
    ) -> None:
        """Download ``url`` to ``tmp`` with bounded HTTP Range windows and stall recovery."""
        idle_read_timeout = min(self.timeout, 45.0)
        client_timeout = httpx.Timeout(
            connect=15.0,
            read=idle_read_timeout,
            write=30.0,
            pool=15.0,
        )
        client, owns = self._get_client(timeout=client_timeout)
        try:
            accept_ranges = False
            total_bytes: int | None = None
            try:
                head_resp = client.head(url, headers=self._headers())
                if head_resp.status_code == 404:
                    raise FileNotFoundError(f"Remote file not found on Hub: {remote_path}")
                if head_resp.status_code == 200:
                    accept_ranges = "bytes" in (head_resp.headers.get("accept-ranges") or "").lower()
                    cl = head_resp.headers.get("content-length")
                    if cl and cl.isdigit():
                        total_bytes = int(cl)
            except FileNotFoundError:
                raise
            except Exception as exc:
                logger.debug("HEAD probe skipped for '%s': %s", remote_path, exc)

            progress, desc, total_for_bar = create_byte_progress(
                f"Downloading {os.path.basename(remote_path)}",
                total_bytes,
            )
            window_size = self.range_chunk_size
            min_window = min(MIN_RANGE_CHUNK_SIZE, self.range_chunk_size)
            consecutive_stalls = 0
            total_retries = 0
            last_exc: Exception | None = None

            def _run_download(task_id: Any = None) -> None:
                nonlocal window_size, consecutive_stalls, total_retries, last_exc, total_bytes, accept_ranges
                while True:
                    downloaded = tmp.stat().st_size if tmp.is_file() else 0
                    if total_bytes is not None and total_bytes > 0 and downloaded >= total_bytes:
                        return

                    extra_headers: dict[str, str] | None = None
                    if accept_ranges and total_bytes is not None and total_bytes > 0:
                        end_byte = min(total_bytes - 1, downloaded + window_size - 1)
                        extra_headers = {"Range": f"bytes={downloaded}-{end_byte}"}
                    elif downloaded > 0:
                        extra_headers = {"Range": f"bytes={downloaded}-"}

                    prev_downloaded = downloaded
                    try:
                        with client.stream("GET", url, headers=self._headers(extra_headers)) as resp:
                            if resp.status_code == 404:
                                raise FileNotFoundError(f"Remote file not found on Hub: {remote_path}")
                            if resp.status_code == 416:
                                tmp.unlink(missing_ok=True)
                                raise RuntimeError("HTTP 416 Range Not Satisfiable; resetting partial file")
                            if resp.status_code >= 500:
                                body = resp.read().decode("utf-8", errors="replace")[:300]
                                raise RuntimeError(f"HTTP {resp.status_code} for {url}: {body}")
                            if resp.status_code not in (200, 206):
                                body = resp.read().decode("utf-8", errors="replace")[:300]
                                raise ValueError(f"HTTP {resp.status_code} for {url}: {body}")

                            resuming = resp.status_code == 206 and downloaded > 0
                            cl_hdr = resp.headers.get("content-length")
                            expected_part = int(cl_hdr) if cl_hdr and cl_hdr.isdigit() else None
                            if not resuming:
                                downloaded = 0
                                if total_bytes is None and expected_part is not None:
                                    total_bytes = expected_part
                                    if progress is not None and task_id is not None:
                                        progress.update(task_id, total=total_bytes, completed=0)

                            mode = "ab" if resuming else "wb"
                            bytes_this_req = 0
                            with open(tmp, mode) as out:
                                for chunk in resp.iter_bytes(chunk_size=READ_STREAM_CHUNK_SIZE):
                                    if not chunk:
                                        continue
                                    out.write(chunk)
                                    bytes_this_req += len(chunk)
                                    if progress is not None and task_id is not None:
                                        progress.update(task_id, advance=len(chunk))

                            if expected_part is not None and bytes_this_req < expected_part:
                                raise http.client.IncompleteRead(b"", expected_part - bytes_this_req)

                        consecutive_stalls = 0
                        if window_size < self.range_chunk_size:
                            window_size = min(self.range_chunk_size, window_size * 2)

                        cur_size = tmp.stat().st_size if tmp.is_file() else 0
                        if accept_ranges and total_bytes is not None and cur_size < total_bytes:
                            continue
                        return
                    except (FileNotFoundError, ValueError):
                        raise
                    except (
                        httpx.HTTPError,
                        TimeoutError,
                        http.client.HTTPException,
                        OSError,
                        RuntimeError,
                    ) as exc:
                        last_exc = exc
                        cur_size = tmp.stat().st_size if tmp.is_file() else 0
                        if cur_size > prev_downloaded:
                            consecutive_stalls = 0
                        else:
                            consecutive_stalls += 1
                        total_retries += 1
                        if accept_ranges and window_size > min_window:
                            window_size = max(min_window, window_size // 2)

                        if consecutive_stalls >= max_consecutive_stalls or total_retries > max_total_retries:
                            raise RuntimeError(
                                f"Failed to download '{remote_path}' from Hub after {total_retries} retries "
                                f"({consecutive_stalls} consecutive stalls at {cur_size / (1024 * 1024):.1f} MB): "
                                f"{last_exc}"
                            ) from last_exc

                        backoff = min(2 ** max(1, consecutive_stalls), 16)
                        logger.warning(
                            "Download stalled for '%s' at %.1f MB (retry %d, stalls=%d/%d): %s. Retrying in %ds...",
                            remote_path,
                            cur_size / (1024 * 1024),
                            total_retries,
                            consecutive_stalls,
                            max_consecutive_stalls,
                            last_exc,
                            backoff,
                        )
                        time.sleep(backoff)

            if progress is not None:
                with progress:
                    initial_done = tmp.stat().st_size if tmp.is_file() else 0
                    task_id = progress.add_task(desc, total=total_for_bar, completed=initial_done)
                    _run_download(task_id=task_id)
            else:
                _run_download(task_id=None)
        finally:
            if owns:
                client.close()

    def download_file(
        self,
        remote_path: str,
        local_path: str | Path,
        *,
        expected_sha256: str | None = None,
    ) -> Path:
        clean = sanitize_remote_path(remote_path)
        dest = Path(local_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")

        if self._try_direct_public_download(clean, tmp, expected_sha256):
            os.replace(tmp, dest)
            return dest

        try:
            self._download_resumable(self._file_url(clean), clean, tmp)
            _verify_digest_if_given(tmp, expected_sha256, clean)
            os.replace(tmp, dest)
            return dest
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def upload_bytes(self, data: bytes, remote_path: str) -> str:
        clean = sanitize_remote_path(remote_path)
        client, owns = self._get_client()
        try:
            resp = client.put(
                self._file_url(clean),
                content=data,
                headers=self._headers({"Content-Type": "application/octet-stream"}),
            )
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"HTTP {resp.status_code} uploading {clean}: {_extract_http_detail(resp)}"
                )
            return clean
        finally:
            if owns:
                client.close()

    def download_bytes(self, remote_path: str) -> bytes:
        clean = sanitize_remote_path(remote_path)
        client, owns = self._get_client()
        try:
            resp = client.get(self._file_url(clean), headers=self._headers())
            if resp.status_code == 404:
                raise FileNotFoundError(f"Remote file not found on Hub: {clean}")
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"HTTP {resp.status_code} downloading {clean}: {_extract_http_detail(resp)}"
                )
            return resp.content
        finally:
            if owns:
                client.close()

    def exists(self, remote_path: str) -> bool:
        clean = sanitize_remote_path(remote_path)
        client, owns = self._get_client(timeout=30.0)
        try:
            resp = client.head(self._file_url(clean), headers=self._headers())
            if resp.status_code == 404:
                return False
            return resp.status_code < 400
        finally:
            if owns:
                client.close()

    def get_size(self, remote_path: str) -> int | None:
        clean = sanitize_remote_path(remote_path)
        client, owns = self._get_client(timeout=30.0)
        try:
            resp = client.head(self._file_url(clean), headers=self._headers())
            if resp.status_code != 200:
                return None
            cl = resp.headers.get("content-length")
            return int(cl) if cl and cl.isdigit() else None
        finally:
            if owns:
                client.close()

    def list_files(self, remote_dir: str) -> list[str]:
        clean = sanitize_remote_path(remote_dir)
        quoted = urllib.parse.quote(clean, safe="/")
        client, owns = self._get_client(timeout=30.0)
        try:
            resp = client.get(
                f"{self.hub_url}/api/storage/list/{quoted}",
                headers=self._headers(),
            )
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            return list(data.get("files", []))
        finally:
            if owns:
                client.close()

    def list_entries(self, remote_dir: str) -> list[dict[str, Any]]:
        clean = sanitize_remote_path(remote_dir) if remote_dir and remote_dir.strip("/") else ""
        if clean:
            quoted = urllib.parse.quote(clean, safe="/")
            url = f"{self.hub_url}/api/storage/list-entries/{quoted}"
        else:
            url = f"{self.hub_url}/api/storage/list-entries"
        client, owns = self._get_client(timeout=30.0)
        try:
            resp = client.get(url, headers=self._headers())
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            return list(data.get("entries", []))
        finally:
            if owns:
                client.close()

    def delete_file(self, remote_path: str) -> bool:
        return self._delete_via_hub(remote_path, recursive=False)

    def delete_recursive(self, remote_path: str) -> bool:
        return self._delete_via_hub(remote_path, recursive=True)

    def _delete_via_hub(self, remote_path: str, *, recursive: bool) -> bool:
        clean = sanitize_remote_path(remote_path)
        url = self._file_url(clean)
        if recursive:
            url = f"{url}?recursive=true"
        client, owns = self._get_client(timeout=60.0)
        try:
            resp = client.delete(url, headers=self._headers())
            if resp.status_code == 404:
                return False
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            return bool(data.get("deleted", True))
        finally:
            if owns:
                client.close()


def init_project_folders(storage: StorageBackend, prefixes: list[str]) -> dict[str, Any]:
    """Create default project folders and upload ``.htaccess`` disabling directory listing."""
    created: list[str] = []
    for prefix in prefixes:
        if not prefix or not prefix.strip("/"):
            continue
        clean = sanitize_remote_path(prefix)
        storage.ensure_dir(clean)
        created.append(clean)
    htaccess_content = b"Options -Indexes\n"
    storage.upload_bytes(htaccess_content, ".htaccess")
    logger.info("Initialized project storage folders: %s (and uploaded .htaccess)", created)
    return {"ok": True, "folders": created, "htaccess": True}


def format_json_bytes(data: Any) -> bytes:
    """Serialize JSON cleanly as UTF-8 bytes."""
    return json.dumps(data, indent=2, sort_keys=False).encode("utf-8")
