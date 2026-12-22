"""Zero-disk RAM-pipe stream reader and Rich byte-transfer progress helpers."""

from __future__ import annotations

import queue
from collections.abc import Callable
from typing import Any

try:
    from rich.progress import (
        BarColumn,
        DownloadColumn,
        Progress,
        TextColumn,
        TimeRemainingColumn,
        TransferSpeedColumn,
    )

    _HAS_RICH = True
except ImportError:  # pragma: no cover - rich is a default dep, fallback for minimal installs
    _HAS_RICH = False


class QueueStreamReader:
    """File-like reader fed asynchronously via a bounded RAM queue (zero-disk upload pipe)."""

    def __init__(self, max_chunks: int = 8) -> None:
        self._queue: queue.Queue[bytes | None] = queue.Queue(maxsize=max_chunks)
        self._buf = bytearray()
        self._eof = False
        self._aborted = False

    def feed(self, chunk: bytes) -> None:
        """Enqueue the next chunk of bytes from the producer."""
        if not chunk or self._aborted:
            return
        self._queue.put(chunk)

    def close(self) -> None:
        """Signal EOF to the consumer."""
        if not self._aborted:
            self._queue.put(None)

    def abort(self) -> None:
        """Abort the stream immediately, unblocking any waiting reader."""
        self._aborted = True
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass

    def read(self, size: int = -1) -> bytes:
        """Read up to ``size`` bytes (or all remaining bytes when ``size < 0``)."""
        if self._aborted:
            raise RuntimeError("Upload stream aborted by client.")
        if size is None or size < 0:
            chunks: list[bytes] = []
            if self._buf:
                chunks.append(bytes(self._buf))
                self._buf.clear()
            while not self._eof:
                item = self._queue.get()
                if self._aborted:
                    raise RuntimeError("Upload stream aborted by client.")
                if item is None:
                    self._eof = True
                    break
                chunks.append(item)
            return b"".join(chunks)

        while len(self._buf) < size and not self._eof:
            item = self._queue.get()
            if self._aborted:
                raise RuntimeError("Upload stream aborted by client.")
            if item is None:
                self._eof = True
                break
            self._buf.extend(item)

        out = bytes(self._buf[:size])
        del self._buf[:size]
        return out


class ProgressFileReader:
    """File-like wrapper that invokes ``on_bytes(n)`` as chunks are read."""

    def __init__(self, fp: Any, on_bytes: Callable[[int], None] | None = None) -> None:
        self._fp = fp
        self._on_bytes = on_bytes

    def read(self, size: int = -1) -> bytes:
        chunk = self._fp.read(size)
        if chunk and self._on_bytes:
            self._on_bytes(len(chunk))
        return chunk

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fp, name)


def create_byte_progress(description: str, total_bytes: int | None) -> tuple[Any, str, int | None]:
    """Create a Rich byte-transfer progress bar if Rich is available, else a no-op tuple."""
    if not _HAS_RICH:
        return None, description, total_bytes
    progress = Progress(
        TextColumn("[bold cyan]{task.description}"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
    )
    return progress, description, total_bytes
