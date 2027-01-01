"""Unified cloud experiment runner executed inside Kaggle and Google Colab VMs.

Supports both:
- **Contract mode** (default): materializes optional feature packs / canonical splits, launches
  ``python -m <entrypoint> --config ... --data-dir ... --output-dir ... --max-runtime-minutes ...``,
  posts 30s heartbeats & streamed logs, honors cooperative cancellation, and archives outputs.
- **Layered-Batch Dataset mode** (``--dataset <name>@<version>``): materializes versioned
  incremental batches via ``DatasetRegistry`` (reusing local mirrors such as ``/kaggle/input/*``
  or Google Drive caches) and passes ``--data-dir`` (plus ``MODELSHUB_DATASET_META_JSON``).
- **Direct input mode**: when no Hub dataset spec is set, a single explicit local dataset mount
  can be passed directly as ``--data-dir`` without copying its contents.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

import httpx

from modelshub.datasets.registry import DatasetRegistry, extract_tar_gz_safely
from modelshub.storage.backends import HubHTTPSBackend, sha256_file

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("modelshub.runner")


def _find_kaggle_mount_fallback(mount: Path, kaggle_input_root: Path = Path("/kaggle/input")) -> Path | None:
    """Locate a Kaggle dataset mounted under nested layouts like ``/kaggle/input/datasets/<owner>/<slug>``."""
    if not kaggle_input_root.is_dir():
        return None
    target_name = mount.name
    if not target_name:
        return None
    for depth_pattern in ("*", "*/*", "*/*/*"):
        for candidate in sorted(kaggle_input_root.glob(depth_pattern)):
            if candidate.is_dir() and candidate.name == target_name:
                return candidate
    return None


def _resolve_data_dir(
    default_dir: Path,
    local_dataset_dirs: list[str],
    materialized_path: str | Path | None = None,
    kaggle_input_root: Path = Path("/kaggle/input"),
) -> Path:
    if materialized_path:
        return Path(materialized_path)

    mounts: list[Path] = []
    for raw_path in local_dataset_dirs:
        if not raw_path.strip():
            continue
        mount = Path(raw_path)
        if not mount.is_dir():
            fallback = _find_kaggle_mount_fallback(mount, kaggle_input_root=kaggle_input_root)
            if fallback is not None:
                logger.info("Resolved Kaggle dataset mount %s -> %s", mount, fallback)
                mount = fallback
            else:
                raise RuntimeError(f"Configured local dataset mount does not exist: {mount}")
        if mount not in mounts:
            mounts.append(mount)

    if len(mounts) > 1:
        raise RuntimeError(
            "Multiple local dataset mounts were provided without a Hub dataset spec; "
            "attach exactly one dataset or use a Hub dataset spec."
        )
    return mounts[0] if mounts else default_dir


def _fetch_pack_metadata(
    client: httpx.Client,
    hub_url: str,
    token: str,
    spec: str,
    kind: str,
) -> dict[str, Any]:
    name, version = spec.split("@", 1) if "@" in spec else (spec, "latest")
    resp = client.get(
        f"{hub_url}/api/packs/{name}/{version}",
        params={"kind": kind},
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _post_heartbeat(
    client: httpx.Client,
    hub_url: str,
    token: str,
    job_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    try:
        resp = client.post(
            f"{hub_url}/api/jobs/{job_id}/heartbeat",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=15.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            return data if isinstance(data, dict) else {}
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Heartbeat post failed for %s: %s", job_id, exc)
    return {}


def _post_log_chunk(
    client: httpx.Client,
    hub_url: str,
    token: str,
    job_id: str,
    content: str,
) -> None:
    if not content:
        return
    try:
        client.post(
            f"{hub_url}/api/jobs/{job_id}/logs",
            json={"content": content},
            headers={"Authorization": f"Bearer {token}"},
            timeout=15.0,
        )
    except httpx.HTTPError as exc:
        logger.warning("Log chunk upload failed for %s: %s", job_id, exc)


def _upload_artifacts(
    storage: HubHTTPSBackend,
    client: httpx.Client,
    hub_url: str,
    token: str,
    job_id: str,
    output_dir: Path,
    runs_prefix: str,
) -> dict[str, Any]:
    summary_metrics: dict[str, Any] = {}
    if not output_dir.is_dir():
        return summary_metrics

    metrics_file = output_dir / "metrics.json"
    if metrics_file.is_file():
        try:
            summary_metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass

    for item in sorted(output_dir.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(output_dir).as_posix()
        remote_key = f"{runs_prefix.strip('/')}/{job_id}/{rel}"
        kind = "config"
        if rel.startswith(("checkpoints/", "weights/")) or item.suffix.lower() in (
            ".pt",
            ".pth",
            ".ckpt",
            ".onnx",
            ".keras",
            ".h5",
            ".safetensors",
        ):
            kind = "checkpoint"
        elif item.name == "eval_predictions.json":
            kind = "eval_predictions"
        elif item.name == "metrics.json":
            kind = "metrics"
        elif item.suffix.lower() in (".png", ".jpg", ".svg"):
            kind = "plot"

        try:
            storage.upload_file(item, remote_key)
            client.post(
                f"{hub_url}/api/jobs/{job_id}/artifacts",
                json={
                    "kind": kind,
                    "remote_key": remote_key,
                    "size_bytes": item.stat().st_size,
                    "sha256": sha256_file(item),
                },
                headers={"Authorization": f"Bearer {token}"},
                timeout=30.0,
            )
            logger.info("Uploaded artifact %s (%s)", remote_key, kind)
        except Exception as exc:
            logger.warning("Failed to upload artifact %s: %s", item, exc)
    return summary_metrics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ModelsHub unified cloud experiment runner.")
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--runner-mode", default="contract", choices=("contract", "dataset"))
    parser.add_argument("--entrypoint", default="train")
    parser.add_argument("--config", required=True)
    parser.add_argument("--dataset", default="")
    parser.add_argument("--batches", default="")
    parser.add_argument("--feature-pack", default="")
    parser.add_argument("--split", default="")
    parser.add_argument("--split-hash", default="")
    parser.add_argument("--resume-checkpoint-remote", default="")
    parser.add_argument("--resume-run-id", default="")
    parser.add_argument("--max-runtime-minutes", type=int, default=660)
    parser.add_argument("--local-dataset-dir", action="append", default=[])
    parser.add_argument("--write-local-cache-dir", default="")
    parser.add_argument("--override", action="append", default=[])
    args = parser.parse_args(argv)

    hub_url = (os.environ.get("HUB_URL") or os.environ.get("HUB_PUBLIC_URL") or "").strip().rstrip("/")
    token = (os.environ.get("HUB_JOB_TOKEN") or os.environ.get("HUB_API_TOKEN") or "").strip()
    public_base = (
        os.environ.get("STORAGE_PUBLIC_BASE_URL")
        or os.environ.get("ARUBA_PUBLIC_BASE_URL")
        or ""
    ).strip().rstrip("/")
    runs_prefix = os.environ.get("STORAGE_RUNS_PREFIX", "runs")
    if not hub_url or not token:
        raise RuntimeError("HUB_URL and HUB_JOB_TOKEN must be set by bootstrap.")

    work_dir = Path(tempfile.mkdtemp(prefix=f"modelshub_run_{args.job_id}_"))
    data_dir = work_dir / "data"
    output_dir = work_dir / "output"
    status_file = work_dir / "hub_status.json"
    data_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    storage = HubHTTPSBackend(hub_url=hub_url, api_token=token, public_base_url=public_base)
    stop_event = threading.Event()
    log_buffer: list[str] = []
    log_lock = threading.Lock()
    dataset_meta: dict[str, Any] = {}

    with httpx.Client(timeout=30.0) as client:
        _post_heartbeat(client, hub_url, token, args.job_id, {"status": "running"})

        if args.dataset:
            registry = DatasetRegistry(storage)
            explicit_batches = (
                [b.strip() for b in args.batches.split(",") if b.strip()] if args.batches else None
            )
            cfg_file = Path(args.config)
            cfg_hash = (
                hashlib.sha256(cfg_file.read_bytes()).hexdigest()[:12]
                if cfg_file.is_file()
                else None
            )
            mirrors: list[Path] = [Path(p) for p in args.local_dataset_dir if str(p).strip()]
            kaggle_input = Path("/kaggle/input")
            if kaggle_input.is_dir():
                for child in sorted(kaggle_input.iterdir()):
                    if child.is_dir() and child not in mirrors:
                        mirrors.append(child)
            mat_path, is_snapshot, dataset_meta = registry.materialize_dataset(
                dataset_spec=args.dataset,
                dest_dir=data_dir,
                config_hash=cfg_hash,
                explicit_batches=explicit_batches,
                local_mirror_dirs=mirrors or None,
                write_mirror_dir=args.write_local_cache_dir or None,
            )
            dataset_meta["materialized_path"] = mat_path
            dataset_meta["is_staged_snapshot"] = is_snapshot

        experiment_data_dir = _resolve_data_dir(
            data_dir,
            args.local_dataset_dir,
            dataset_meta.get("materialized_path"),
        )

        if args.feature_pack:
            meta = _fetch_pack_metadata(client, hub_url, token, args.feature_pack, "feature_pack")
            archive_path = work_dir / Path(meta["remote_key"]).name
            storage.download_file(
                meta["remote_key"],
                archive_path,
                expected_sha256=meta.get("sha256") or None,
            )
            if archive_path.name.endswith((".tar.gz", ".tgz")):
                extract_tar_gz_safely(archive_path, data_dir / "feature_pack")
            else:
                dest = data_dir / "feature_pack"
                dest.mkdir(parents=True, exist_ok=True)
                archive_path.replace(dest / archive_path.name)

        if args.split:
            meta = _fetch_pack_metadata(client, hub_url, token, args.split, "split")
            split_dest = data_dir / "splits.json"
            storage.download_file(
                meta["remote_key"],
                split_dest,
                expected_sha256=meta.get("sha256") or None,
            )

        resume_local: str | None = None
        if args.resume_checkpoint_remote:
            resume_dest = work_dir / "resume" / Path(args.resume_checkpoint_remote).name
            storage.download_file(args.resume_checkpoint_remote, resume_dest)
            resume_local = str(resume_dest)

        cmd = [
            sys.executable,
            "-m",
            args.entrypoint,
            "--config",
            args.config,
            "--data-dir",
            str(experiment_data_dir),
            "--output-dir",
            str(output_dir),
            "--max-runtime-minutes",
            str(args.max_runtime_minutes),
        ]
        if resume_local:
            cmd.extend(["--resume-from", resume_local])
        if args.resume_run_id:
            cmd.extend(["--resume-run-id", args.resume_run_id])
        cmd.extend(args.override)

        env = os.environ.copy()
        env["HUB_STATUS_FILE"] = str(status_file)
        if dataset_meta:
            env["MODELSHUB_DATASET_META_JSON"] = json.dumps(dataset_meta, default=str)
            env["WOMODELS_DATASET_META_JSON"] = env["MODELSHUB_DATASET_META_JSON"]
        if Path("/kaggle/input").is_dir():
            env["KAGGLE_INPUT_DIR"] = "/kaggle/input"

        active_proc: list[subprocess.Popen[str]] = []

        def _reporter() -> None:
            while not stop_event.wait(30.0):
                payload: dict[str, Any] = {"status": "running"}
                if status_file.is_file():
                    try:
                        payload.update(json.loads(status_file.read_text(encoding="utf-8")))
                    except json.JSONDecodeError:
                        pass
                hb_res = _post_heartbeat(client, hub_url, token, args.job_id, payload)
                with log_lock:
                    chunk = "".join(log_buffer)
                    log_buffer.clear()
                _post_log_chunk(client, hub_url, token, args.job_id, chunk)
                if hb_res.get("cancel_requested") and active_proc:
                    logger.warning("Cancel requested by Hub; terminating experiment subprocess...")
                    try:
                        active_proc[0].terminate()
                    except OSError:
                        pass

        hb_thread = threading.Thread(target=_reporter, name="hub-heartbeat", daemon=True)
        hb_thread.start()

        rc = 1
        err_msg: str | None = None
        try:
            logger.info("Executing experiment: %s", " ".join(cmd))
            proc = subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            active_proc.append(proc)
            assert proc.stdout is not None
            for line in proc.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                with log_lock:
                    log_buffer.append(line)
            rc = proc.wait()
            if rc != 0:
                err_msg = f"Experiment exited with code {rc}"
        except Exception as exc:
            err_msg = str(exc)
            logger.exception("Experiment failed: %s", exc)
        finally:
            stop_event.set()
            hb_thread.join(timeout=5.0)
            with log_lock:
                remaining_logs = "".join(log_buffer)
                log_buffer.clear()
            _post_log_chunk(client, hub_url, token, args.job_id, remaining_logs)
            summary = _upload_artifacts(
                storage, client, hub_url, token, args.job_id, output_dir, runs_prefix
            )
            final_payload: dict[str, Any] = {
                "status": "completed" if rc == 0 else "failed",
                "summary_metrics": summary,
            }
            if err_msg:
                final_payload["error"] = err_msg
            _post_heartbeat(client, hub_url, token, args.job_id, final_payload)
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
