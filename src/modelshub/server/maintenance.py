"""Automated maintenance: expired sessions/tickets, LRU cache enforcement, and log retention."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from modelshub.server.db import HubDatabase
from modelshub.storage.cache import ArchiveCache

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = {"queued", "running", "submitted_to_kaggle"}


def run_maintenance_cycle(
    *,
    db: HubDatabase,
    archive_cache: ArchiveCache,
    logs_dir: Path,
    log_retention_days: int = 30,
) -> dict[str, Any]:
    """Execute one maintenance pass and return a summary of cleaned resources."""
    now = time.time()

    purged_sessions = db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    ticket_cutoff = now - 86400.0
    purged_tickets = db.execute(
        "DELETE FROM bootstrap_tickets WHERE expires_at < ? OR (redeemed_at IS NOT NULL AND redeemed_at < ?)",
        (now, ticket_cutoff),
    )

    cache_res = archive_cache.enforce_limit()

    pruned_logs = 0
    if log_retention_days > 0 and logs_dir.is_dir():
        active_rows = db.fetch_all(
            "SELECT id FROM jobs WHERE status IN ('queued', 'running', 'submitted_to_kaggle')"
        )
        active_ids = {str(r["id"]) for r in active_rows}
        cutoff_ts = now - (log_retention_days * 86400.0)
        for log_file in list(logs_dir.glob("*.log")):
            if log_file.stem in active_ids:
                continue
            try:
                if log_file.stat().st_mtime < cutoff_ts:
                    log_file.unlink(missing_ok=True)
                    pruned_logs += 1
            except OSError:
                pass

    summary = {
        "ok": True,
        "purged_sessions": purged_sessions,
        "purged_tickets": purged_tickets,
        "evicted_cache_files": cache_res["evicted_files"],
        "freed_cache_mb": cache_res["freed_mb"],
        "pruned_logs": pruned_logs,
    }
    logger.info("Maintenance cycle completed: %s", summary)
    return summary
