"""SQLite-backed JobManager with single-use bootstrap tickets, heartbeats, and log scrubbing."""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from modelshub.server.auth.tokens import (
    generate_bootstrap_ticket,
    hash_secret,
    mint_job_token,
)
from modelshub.server.auth.vault import CredentialVault, SecretRedactor
from modelshub.server.compute.colab import ColabDispatcher
from modelshub.server.compute.kaggle import KaggleDispatcher
from modelshub.server.config import HubSettings
from modelshub.server.db import HubDatabase, utc_now_iso
from modelshub.server.notifications.telegram import TelegramNotifier
from modelshub.server.schemas import JobHeartbeatRequest, JobSubmitRequest
from modelshub.storage.backends import (
    StorageBackend,
    build_public_url,
    sanitize_remote_path,
)

logger = logging.getLogger(__name__)


class JobManager:
    """Orchestrates multi-user experiment jobs across isolated Kaggle & Colab profiles."""

    def __init__(
        self,
        *,
        db: HubDatabase,
        settings: HubSettings,
        vault: CredentialVault,
        redactor: SecretRedactor,
        storage: StorageBackend,
        kaggle: KaggleDispatcher,
        colab: ColabDispatcher,
        jwt_secret: str,
        notifier: TelegramNotifier | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.vault = vault
        self.redactor = redactor
        self.storage = storage
        self.kaggle = kaggle
        self.colab = colab
        self.jwt_secret = jwt_secret
        self.notifier = notifier
        self.logs_dir = settings.hub_data_dir / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._log_lock = threading.RLock()

    def _get_user_prefs(self, user_id: str) -> dict[str, Any]:
        row = self.db.fetch_one("SELECT preferences_json FROM users WHERE id = ?", (user_id,))
        if not row:
            return {}
        try:
            parsed = json.loads(row.get("preferences_json") or "{}")
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _notify(self, event: str, job: dict[str, Any] | None) -> None:
        if self.notifier is None or job is None:
            return
        try:
            prefs = self._get_user_prefs(str(job.get("created_by") or ""))
            self.notifier.notify_job_event(event, job, prefs)
        except Exception as exc:
            logger.warning("Failed to dispatch Telegram notification (%s): %s", event, exc)

    def get_user_credential(self, user_id: str, provider: str) -> dict[str, Any] | None:
        row = self.db.fetch_one(
            "SELECT * FROM user_credentials WHERE user_id = ? AND provider = ?",
            (user_id, provider),
        )
        if not row:
            # Optional solo server-wide fallback for Kaggle / MLflow when configured in env
            if provider == "kaggle" and self.settings.kaggle_api_token.strip():
                self.redactor.register(self.settings.kaggle_api_token)
                return {
                    "username": self.settings.kaggle_username.strip() or "user",
                    "secret": self.settings.kaggle_api_token.strip(),
                }
            if provider == "mlflow" and self.settings.mlflow_tracking_password.strip():
                self.redactor.register(self.settings.mlflow_tracking_password)
                return {
                    "username": self.settings.mlflow_tracking_username.strip(),
                    "secret": self.settings.mlflow_tracking_password.strip(),
                }
            return None

        decrypted = self.vault.decrypt_payload(row["encrypted_payload"])
        if row.get("username") and not decrypted.get("username"):
            decrypted["username"] = row["username"]
        self.redactor.register_many(
            [
                str(decrypted.get("secret") or ""),
                str(decrypted.get("legacy_key") or ""),
            ]
        )
        return decrypted

    def _busy_kaggle_slots(self, user_id: str) -> set[str]:
        rows = self.db.fetch_all(
            """
            SELECT kaggle_slot FROM jobs
            WHERE created_by = ? AND backend = 'kaggle'
              AND status IN ('queued', 'running', 'submitted_to_kaggle')
              AND kaggle_slot IS NOT NULL
            """,
            (user_id,),
        )
        return {str(r["kaggle_slot"]) for r in rows if r.get("kaggle_slot")}

    def serialize_job(self, row: dict[str, Any]) -> dict[str, Any]:
        author = self.db.fetch_one(
            "SELECT display_name, email FROM users WHERE id = ?",
            (row["created_by"],),
        )
        artifacts = self.db.fetch_all(
            "SELECT id, kind, remote_key, public_url, size_bytes, sha256, created_at FROM job_artifacts WHERE job_id = ? ORDER BY created_at DESC",
            (row["id"],),
        )
        return {
            "job_id": row["id"],
            "parent_job_id": row["parent_job_id"],
            "created_by": row["created_by"],
            "author_name": author["display_name"] if author else row["created_by"],
            "author_email": author["email"] if author else "",
            "backend": row["backend"],
            "kaggle_slot": row["kaggle_slot"],
            "gpu": row["gpu"],
            "model_family": row["model_family"],
            "runner_mode": row.get("runner_mode") or "contract",
            "entrypoint": row["entrypoint"],
            "config_path": row["config_path"],
            "overrides": json.loads(row["overrides_json"] or "[]"),
            "git_branch": row["git_branch"],
            "git_commit": row["git_commit"],
            "dataset_spec": row.get("dataset_spec"),
            "batches": json.loads(row.get("batches_json") or "[]"),
            "gdrive_cache_dir": row.get("gdrive_cache_dir"),
            "feature_pack_spec": row["feature_pack_spec"],
            "split_spec": row["split_spec"],
            "split_hash": row["split_hash"],
            "kaggle_dataset_sources": json.loads(row["kaggle_dataset_sources_json"] or "[]"),
            "max_runtime_minutes": row["max_runtime_minutes"],
            "resume_checkpoint_remote": row["resume_checkpoint_remote"],
            "resume_run_id": row["resume_run_id"],
            "status": row["status"],
            "progress": json.loads(row["progress_json"] or "{}"),
            "summary_metrics": json.loads(row["summary_metrics_json"] or "{}"),
            "mlflow_run_id": row["mlflow_run_id"],
            "mlflow_url": row["mlflow_url"],
            "mlflow_uri": self.settings.mlflow_tracking_uri,
            "error": row["error"],
            "artifacts": artifacts,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "last_heartbeat_at": row["last_heartbeat_at"],
        }

    def get_job_row(self, job_id: str) -> dict[str, Any] | None:
        return self.db.fetch_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        row = self.get_job_row(job_id)
        return self.serialize_job(row) if row else None

    def list_jobs(
        self,
        *,
        backend: str | None = None,
        status: str | None = None,
        model_family: str | None = None,
        created_by: str | None = None,
        limit: int = 50,
    ) -> tuple[int, list[dict[str, Any]]]:
        clauses: list[str] = []
        params: list[Any] = []
        if backend:
            items = [b.strip().lower() for b in backend.split(",") if b.strip()]
            if items:
                clauses.append(f"LOWER(backend) IN ({','.join('?' for _ in items)})")
                params.extend(items)
        if status:
            items = [s.strip().lower() for s in status.split(",") if s.strip()]
            if items:
                clauses.append(f"LOWER(status) IN ({','.join('?' for _ in items)})")
                params.extend(items)
        if model_family:
            clauses.append("LOWER(model_family) = LOWER(?)")
            params.append(model_family.strip())
        if created_by:
            clauses.append("created_by = ?")
            params.append(created_by)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        count_row = self.db.fetch_one(f"SELECT COUNT(*) AS cnt FROM jobs {where_sql}", tuple(params))
        total = int(count_row["cnt"]) if count_row else 0
        clamped = max(1, min(500, int(limit)))
        rows = self.db.fetch_all(
            f"SELECT * FROM jobs {where_sql} ORDER BY created_at DESC LIMIT ?",
            (*params, clamped),
        )
        return total, [self.serialize_job(r) for r in rows]

    def issue_bootstrap_ticket(self, job_id: str, user_id: str) -> str:
        raw, t_hash = generate_bootstrap_ticket()
        expires_at = time.time() + max(60, self.settings.bootstrap_ticket_ttl_sec)
        self.db.execute(
            """
            INSERT INTO bootstrap_tickets (ticket_hash, job_id, user_id, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (t_hash, job_id, user_id, expires_at, utc_now_iso()),
        )
        return raw

    def redeem_bootstrap_ticket(self, ticket: str) -> dict[str, Any] | None:
        """Atomically redeem a single-use bootstrap ticket and return a job-scoped env bundle."""
        t_hash = hash_secret(ticket.strip())
        now = time.time()
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT * FROM bootstrap_tickets WHERE ticket_hash = ?",
                (t_hash,),
            ).fetchone()
            if row is None or row["redeemed_at"] is not None or float(row["expires_at"]) < now:
                return None
            conn.execute(
                "UPDATE bootstrap_tickets SET redeemed_at = ? WHERE ticket_hash = ?",
                (now, t_hash),
            )
            job_id = str(row["job_id"])
            user_id = str(row["user_id"])

        job_row = self.get_job_row(job_id)
        if not job_row:
            return None

        ttl_sec = (int(job_row["max_runtime_minutes"] or 660) + 30) * 60
        job_token = mint_job_token(
            jwt_secret=self.jwt_secret,
            job_id=job_id,
            user_id=user_id,
            ttl_seconds=ttl_sec,
        )

        user_mlflow = self.get_user_credential(user_id, "mlflow") or {}
        user_github = self.get_user_credential(user_id, "github") or {}
        github_token = str(user_github.get("secret") or self.settings.github_token or "")

        prefs = self._get_user_prefs(user_id)
        mlflow_experiment = str(
            prefs.get("default_mlflow_experiment") or self.settings.hub_project_name
        )

        env_bundle: dict[str, str] = {
            "HUB_URL": self.settings.normalized_public_url,
            "HUB_JOB_TOKEN": job_token,
            "STORAGE_PUBLIC_BASE_URL": self.settings.effective_public_base_url,
            "ARUBA_PUBLIC_BASE_URL": self.settings.effective_public_base_url,
            "STORAGE_DATASETS_PREFIX": self.settings.storage_datasets_prefix,
            "STORAGE_SPLITS_PREFIX": self.settings.storage_splits_prefix,
            "STORAGE_FEATURE_PACKS_PREFIX": self.settings.storage_feature_packs_prefix,
            "STORAGE_RUNS_PREFIX": self.settings.storage_runs_prefix,
            "STORAGE_CHECKPOINTS_PREFIX": self.settings.storage_checkpoints_prefix,
            "GITHUB_TOKEN": github_token,
            "MLFLOW_TRACKING_URI": self.settings.mlflow_tracking_uri,
            "MLFLOW_TRACKING_USERNAME": str(user_mlflow.get("username") or ""),
            "MLFLOW_TRACKING_PASSWORD": str(user_mlflow.get("secret") or ""),
            "MLFLOW_EXPERIMENT_NAME": mlflow_experiment,
            "MODELSHUB_JOB_ID": job_id,
            "MODELSHUB_SPLIT_HASH": str(job_row.get("split_hash") or ""),
            "MODELSHUB_FEATURE_PACK": str(job_row.get("feature_pack_spec") or ""),
        }
        self.redactor.register_many(
            [job_token, github_token, env_bundle["MLFLOW_TRACKING_PASSWORD"]]
        )
        return {"ok": True, "job_id": job_id, "env": env_bundle}

    def submit(
        self,
        *,
        user_id: str,
        req: JobSubmitRequest,
        async_exec: bool = True,
        user_preferences: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        prefs = user_preferences or {}
        resolved_gpu = req.gpu or (
            "2xT4" if req.backend == "kaggle" else str(prefs.get("default_gpu") or "L4")
        )
        ds_sources = req.kaggle_dataset_sources or list(
            prefs.get("default_kaggle_dataset_sources") or []
        )
        entrypoint = req.entrypoint or self.settings.default_entrypoint
        git_branch = req.git_branch or self.settings.default_branch
        runner_mode = "dataset" if (req.runner_mode == "dataset" or req.dataset_spec) else "contract"

        kaggle_slot: str | None = req.kaggle_slot
        if req.backend == "kaggle":
            k_creds = self.get_user_credential(user_id, "kaggle")
            username = str((k_creds or {}).get("username") or "user")
            busy = self._busy_kaggle_slots(user_id)
            kaggle_slot = self.kaggle.choose_slot(username, busy, explicit_slot=req.kaggle_slot)

        job_id = f"{req.backend}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        now = utc_now_iso()
        self.db.execute(
            """
            INSERT INTO jobs (
                id, parent_job_id, created_by, backend, kaggle_slot, gpu, model_family,
                runner_mode, entrypoint, config_path, overrides_json, git_branch, git_commit,
                dataset_spec, batches_json, gdrive_cache_dir,
                feature_pack_spec, split_spec, split_hash, kaggle_dataset_sources_json,
                max_runtime_minutes, resume_checkpoint_remote, resume_run_id,
                status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
            """,
            (
                job_id,
                req.parent_job_id,
                user_id,
                req.backend,
                kaggle_slot,
                resolved_gpu,
                req.model_family,
                runner_mode,
                entrypoint,
                req.config_path,
                json.dumps(req.overrides),
                git_branch,
                req.git_commit,
                req.dataset_spec,
                json.dumps(req.batches),
                req.gdrive_cache_dir,
                req.feature_pack_spec,
                req.split_spec,
                req.split_hash,
                json.dumps(ds_sources),
                req.max_runtime_minutes,
                req.resume_checkpoint_remote,
                req.resume_run_id,
                now,
                now,
            ),
        )

        if async_exec:
            thread = threading.Thread(
                target=self._execute_job,
                args=(job_id, user_id),
                name=f"job-{job_id}",
                daemon=True,
            )
            thread.start()
        else:
            self._execute_job(job_id, user_id)

        result = self.get_job(job_id)
        assert result is not None
        self._notify("submit", result)
        return result

    def _log_path(self, job_id: str) -> Path:
        clean = sanitize_remote_path(job_id)
        return self.logs_dir / f"{clean}.log"

    def append_logs(self, job_id: str, content: str) -> None:
        if not content:
            return
        scrubbed = self.redactor.scrub(content)
        path = self._log_path(job_id)
        with self._log_lock, open(path, "a", encoding="utf-8") as fp:
            fp.write(scrubbed)
            if not scrubbed.endswith("\n"):
                fp.write("\n")

    def read_logs(self, job_id: str, tail_lines: int = 200) -> str:
        path = self._log_path(job_id)
        if not path.is_file():
            return ""
        raw = path.read_text(encoding="utf-8", errors="replace")
        scrubbed = self.redactor.scrub(raw)
        lines = scrubbed.splitlines()
        return "\n".join(lines[-max(1, int(tail_lines)) :])

    def read_logs_from_offset(self, job_id: str, byte_offset: int = 0) -> tuple[str, int]:
        """Read newly appended redacted log text starting at ``byte_offset``."""
        path = self._log_path(job_id)
        if not path.is_file():
            return "", 0
        with self._log_lock, open(path, "rb") as fp:
            fp.seek(0, 2)
            size = fp.tell()
            start = max(0, min(byte_offset, size))
            if start >= size:
                return "", size
            fp.seek(start)
            raw_bytes = fp.read()
            new_offset = fp.tell()
        text = raw_bytes.decode("utf-8", errors="replace")
        return self.redactor.scrub(text), new_offset

    def _update_job_fields(self, job_id: str, **fields: Any) -> None:
        fields["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        params = (*fields.values(), job_id)
        self.db.execute(f"UPDATE jobs SET {cols} WHERE id = ?", params)

    def _execute_job(self, job_id: str, user_id: str) -> None:
        job_row = self.get_job_row(job_id)
        if not job_row:
            return
        log_file = self._log_path(job_id)
        self._update_job_fields(job_id, status="running", started_at=utc_now_iso())

        try:
            ticket = self.issue_bootstrap_ticket(job_id, user_id)
            if job_row["backend"] == "kaggle":
                creds = self.get_user_credential(user_id, "kaggle")
                if not creds or not (creds.get("secret") or creds.get("legacy_key")):
                    raise RuntimeError(
                        "No Kaggle credentials configured for your account. "
                        "Add them in Settings or run `modelshub creds set-kaggle`."
                    )
                slug = job_row["kaggle_slot"] or self.kaggle.slot_slug(
                    str(creds.get("username") or "user"), 1
                )
                self.kaggle.push_kernel(
                    user_id=user_id,
                    creds=creds,
                    job=job_row,
                    slug=slug,
                    repo_url=self.settings.repo_url,
                    hub_public_url=self.settings.normalized_public_url,
                    bootstrap_ticket=ticket,
                    log_file=log_file,
                )
                self._update_job_fields(job_id, status="submitted_to_kaggle", kaggle_slot=slug)
            else:
                creds = self.get_user_credential(user_id, "colab")
                if not creds:
                    raise RuntimeError(
                        "No Google Colab ADC credentials configured for your account. "
                        "Add them in Settings or run `modelshub creds link-colab`."
                    )
                self.colab.run_job(
                    user_id=user_id,
                    creds=creds,
                    job=job_row,
                    repo_url=self.settings.repo_url,
                    hub_public_url=self.settings.normalized_public_url,
                    bootstrap_ticket=ticket,
                    log_file=log_file,
                )
                self._update_job_fields(job_id, status="completed", finished_at=utc_now_iso())
                self._notify("complete", self.get_job(job_id))
        except Exception as exc:
            err_text = self.redactor.scrub(str(exc))
            logger.exception("Job %s failed: %s", job_id, err_text)
            self.append_logs(job_id, f"[HUB ERROR] {err_text}")
            self._update_job_fields(
                job_id,
                status="failed",
                error=err_text,
                finished_at=utc_now_iso(),
            )
            self._notify("fail", self.get_job(job_id))

    def record_heartbeat(self, job_id: str, hb: JobHeartbeatRequest) -> dict[str, Any]:
        row = self.get_job_row(job_id)
        if not row:
            raise KeyError(f"Job not found: {job_id}")
        progress = json.loads(row["progress_json"] or "{}")
        if hb.epoch is not None:
            progress["epoch"] = hb.epoch
        if hb.total_epochs is not None:
            progress["total_epochs"] = hb.total_epochs
        if hb.eta_sec is not None:
            progress["eta_sec"] = hb.eta_sec
        if hb.gpu_name is not None:
            progress["gpu_name"] = hb.gpu_name
        if hb.gpu_mem_mb is not None:
            progress["gpu_mem_mb"] = hb.gpu_mem_mb
        if hb.latest_metrics:
            progress["latest_metrics"] = hb.latest_metrics

        summary = json.loads(row["summary_metrics_json"] or "{}")
        if hb.summary_metrics:
            summary.update(hb.summary_metrics)

        updates: dict[str, Any] = {
            "progress_json": json.dumps(progress),
            "summary_metrics_json": json.dumps(summary),
            "last_heartbeat_at": utc_now_iso(),
        }
        prev_status = str(row.get("status") or "").lower()
        new_status = prev_status
        if hb.status and prev_status != "cancelled":
            new_status = str(hb.status).lower()
            updates["status"] = hb.status
            if hb.status in ("completed", "failed", "cancelled", "timed_out"):
                updates["finished_at"] = utc_now_iso()
        if hb.mlflow_run_id:
            updates["mlflow_run_id"] = hb.mlflow_run_id
        if hb.mlflow_url:
            updates["mlflow_url"] = hb.mlflow_url
        if hb.error:
            updates["error"] = self.redactor.scrub(hb.error)

        self._update_job_fields(job_id, **updates)
        job = self.get_job(job_id)
        assert job is not None
        if new_status != prev_status:
            if new_status == "completed":
                self._notify("complete", job)
            elif new_status in ("failed", "timed_out"):
                self._notify("fail", job)
        job["cancel_requested"] = bool(
            (job.get("progress") or {}).get("cancel_requested")
            or job.get("status") == "cancelled"
        )
        return job

    def stop_job(self, job_id: str, *, requested_by: str) -> dict[str, Any]:
        row = self.get_job_row(job_id)
        if not row:
            raise KeyError(f"Job not found: {job_id}")
        current_status = str(row.get("status") or "").lower()
        if current_status in ("completed", "failed", "cancelled"):
            job = self.get_job(job_id)
            assert job is not None
            return {
                "ok": True,
                "already_stopped": True,
                "job": job,
                "detail": f"Job already {current_status}.",
            }

        progress = json.loads(row.get("progress_json") or "{}")
        progress["cancel_requested"] = True
        progress["cancelled_by"] = requested_by
        detail = f"Stop requested by {requested_by}."

        if row["backend"] == "colab":
            owner_creds = self.get_user_credential(row["created_by"], "colab")
            if owner_creds:
                try:
                    res = self.colab.stop_session(row["created_by"], owner_creds, job_id)
                    detail = f"Colab session '{job_id}' stop issued (rc={res['returncode']})."
                except Exception as exc:
                    detail = f"Marked cancelled; Colab stop warning: {exc}"
        elif row["backend"] == "kaggle":
            detail = (
                "Marked cancelled and signalled runner to terminate on next heartbeat "
                "(Kaggle kernel will save & exit cleanly)."
            )

        self.append_logs(job_id, f"[HUB] {detail}")
        self._update_job_fields(
            job_id,
            status="cancelled",
            progress_json=json.dumps(progress),
            error=f"Stopped by {requested_by}",
            finished_at=utc_now_iso(),
        )
        job = self.get_job(job_id)
        assert job is not None
        self._notify("stop", job)
        return {"ok": True, "already_stopped": False, "job": job, "detail": detail}

    def register_artifact(
        self,
        *,
        job_id: str,
        kind: str,
        remote_key: str,
        size_bytes: int,
        sha256: str,
    ) -> dict[str, Any]:
        clean = sanitize_remote_path(remote_key)
        art_id = f"art-{secrets.token_hex(6)}"
        public_url = build_public_url(self.settings.effective_public_base_url, clean)
        now = utc_now_iso()
        self.db.execute(
            """
            INSERT INTO job_artifacts (id, job_id, kind, remote_key, public_url, size_bytes, sha256, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (art_id, job_id, kind, clean, public_url, size_bytes, sha256, now),
        )
        return {
            "id": art_id,
            "job_id": job_id,
            "kind": kind,
            "remote_key": clean,
            "public_url": public_url,
            "size_bytes": size_bytes,
            "sha256": sha256,
            "created_at": now,
        }

    def prune_jobs(
        self,
        *,
        statuses: list[str] | None = None,
        backend: str | None = None,
        delete_all: bool = False,
        keep_latest: int = 0,
    ) -> dict[str, Any]:
        default_statuses = {"failed", "superseded", "cancelled"}
        explicit = {s.strip().lower() for s in statuses if s.strip()} if statuses else None
        _, all_jobs = self.list_jobs(backend=backend, limit=500)
        keep_ids = {j["job_id"] for j in all_jobs[: max(0, int(keep_latest))]}

        deleted: list[str] = []
        for job in all_jobs:
            jid = job["job_id"]
            if jid in keep_ids:
                continue
            st = str(job["status"]).lower()
            if explicit is not None:
                remove = st in explicit
            elif delete_all:
                remove = st != "running"
            else:
                remove = st in default_statuses
            if not remove:
                continue
            self.db.execute("DELETE FROM jobs WHERE id = ?", (jid,))
            self._log_path(jid).unlink(missing_ok=True)
            deleted.append(jid)

        remaining_row = self.db.fetch_one("SELECT COUNT(*) AS cnt FROM jobs")
        return {
            "ok": True,
            "deleted": len(deleted),
            "deleted_ids": deleted,
            "remaining": int(remaining_row["cnt"]) if remaining_row else 0,
        }

    def leaderboard(self, limit: int = 100) -> list[dict[str, Any]]:
        _, jobs = self.list_jobs(limit=limit)
        canonical_split = self.db.fetch_one(
            "SELECT split_hash FROM feature_packs WHERE kind = 'split' ORDER BY created_at DESC LIMIT 1"
        )
        canonical_hash = canonical_split["split_hash"] if canonical_split else ""
        primary_metric = (
            self.settings.leaderboard_metrics_list[0]
            if self.settings.leaderboard_metrics_list
            else "val_loss"
        )
        entries: list[dict[str, Any]] = []
        for job in jobs:
            summary = job.get("summary_metrics") or {}
            nested = summary.get("metrics") if isinstance(summary.get("metrics"), dict) else summary
            numeric_metrics = {
                str(k): float(v)
                for k, v in (nested.items() if isinstance(nested, dict) else [])
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            }
            entries.append(
                {
                    **job,
                    "metrics": numeric_metrics,
                    "canonical_split_match": (
                        bool(job["split_hash"]) and job["split_hash"] == canonical_hash
                        if canonical_hash
                        else True
                    ),
                }
            )
        entries.sort(
            key=lambda e: float((e.get("metrics") or {}).get(primary_metric, float("inf")))
        )
        return entries

    def load_eval_predictions(self, job_id: str) -> dict[str, Any] | None:
        key = f"{self.settings.storage_runs_prefix.strip('/')}/{sanitize_remote_path(job_id)}/eval_predictions.json"
        if not self.storage.exists(key):
            return None
        return json.loads(self.storage.download_bytes(key).decode("utf-8"))
