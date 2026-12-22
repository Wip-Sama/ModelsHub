"""Thread-safe SQLite (WAL mode) persistence layer for ModelsHub."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    oidc_sub TEXT UNIQUE NOT NULL,
    email TEXT NOT NULL,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    oidc_groups_json TEXT NOT NULL DEFAULT '[]',
    preferences_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    last_login_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT UNIQUE NOT NULL,
    expires_at REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_tokens (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_prefix TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    scopes_json TEXT NOT NULL,
    expires_at REAL,
    revoked_at TEXT,
    last_used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_credentials (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    masked_hint TEXT NOT NULL DEFAULT '',
    encrypted_payload TEXT NOT NULL,
    last_verified_at TEXT,
    verification_status TEXT NOT NULL DEFAULT 'unverified',
    verification_message TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, provider)
);

CREATE TABLE IF NOT EXISTS bootstrap_tickets (
    ticket_hash TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    expires_at REAL NOT NULL,
    redeemed_at REAL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feature_packs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'feature_pack',
    sha256 TEXT NOT NULL DEFAULT '',
    split_hash TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    remote_key TEXT NOT NULL,
    public_url TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(kind, name, version)
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    parent_job_id TEXT,
    created_by TEXT NOT NULL REFERENCES users(id),
    backend TEXT NOT NULL,
    kaggle_slot TEXT,
    gpu TEXT NOT NULL,
    model_family TEXT NOT NULL DEFAULT 'custom',
    runner_mode TEXT NOT NULL DEFAULT 'contract',
    entrypoint TEXT NOT NULL DEFAULT 'train',
    config_path TEXT NOT NULL,
    overrides_json TEXT NOT NULL DEFAULT '[]',
    git_branch TEXT NOT NULL DEFAULT 'main',
    git_commit TEXT NOT NULL DEFAULT '',
    dataset_spec TEXT,
    batches_json TEXT NOT NULL DEFAULT '[]',
    gdrive_cache_dir TEXT,
    feature_pack_spec TEXT,
    split_spec TEXT,
    split_hash TEXT NOT NULL DEFAULT '',
    kaggle_dataset_sources_json TEXT NOT NULL DEFAULT '[]',
    max_runtime_minutes INTEGER NOT NULL DEFAULT 660,
    resume_checkpoint_remote TEXT,
    resume_run_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    progress_json TEXT NOT NULL DEFAULT '{}',
    summary_metrics_json TEXT NOT NULL DEFAULT '{}',
    mlflow_run_id TEXT,
    mlflow_url TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    last_heartbeat_at TEXT
);

CREATE TABLE IF NOT EXISTS job_artifacts (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    remote_key TEXT NOT NULL,
    public_url TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_created_by ON jobs(created_by);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_job_artifacts_job_id ON job_artifacts(job_id);
CREATE INDEX IF NOT EXISTS idx_api_tokens_user_id ON api_tokens(user_id);
CREATE INDEX IF NOT EXISTS idx_feature_packs_kind_name ON feature_packs(kind, name);
"""

_JOB_MIGRATIONS: list[tuple[str, str]] = [
    ("runner_mode", "TEXT NOT NULL DEFAULT 'contract'"),
    ("dataset_spec", "TEXT"),
    ("batches_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("gdrive_cache_dir", "TEXT"),
]


class HubDatabase:
    """Thread-safe SQLite database manager using WAL mode."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a locked transactional SQLite connection."""
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def init_schema(self) -> None:
        """Create all tables and indexes idempotently and run additive column migrations."""
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)
            user_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "oidc_groups_json" not in user_cols:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN oidc_groups_json TEXT NOT NULL DEFAULT '[]'"
                )
            job_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            for col_name, col_def in _JOB_MIGRATIONS:
                if col_name not in job_cols:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_def}")
                    logger.info("Migrated jobs table: added %s column.", col_name)
        logger.info("Initialized SQLite WAL database at %s", self.db_path)

    def fetch_one(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(query, params).fetchone()
            return dict(row) if row is not None else None

    def fetch_all(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> int:
        with self.connection() as conn:
            cursor = conn.execute(query, params)
            return cursor.rowcount
