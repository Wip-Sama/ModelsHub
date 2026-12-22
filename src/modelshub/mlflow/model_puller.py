"""Project-agnostic retrieval of remotely trained models and metadata.

Supports pulling from:
  1. MLflow Model Registry (e.g. ``my-model@1`` or ``my-model@latest``)
  2. Raw MLflow Run IDs (e.g. ``run:<32-hex>`` or a 32-hex run ID directly)
  3. Hub/FTP archived job checkpoints (e.g. ``storage:<job_id>`` or legacy ``aruba:<job_id>``)
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from modelshub.mlflow.auth import configure_mlflow_auth
from modelshub.storage.backends import StorageBackend

logger = logging.getLogger(__name__)

_RUN_ID_RE = re.compile(r"^[0-9a-fA-F]{32}$")

WEIGHT_EXTENSIONS = (".pt", ".pth", ".ckpt", ".onnx", ".keras", ".h5", ".safetensors")

_VARIANT_FILENAMES: dict[str, tuple[str, ...]] = {
    "best_ema": ("checkpoint_best_ema.pth", "best_ema.pth", "best_ema.pt"),
    "best_total": ("checkpoint_best_total.pth", "best_total.pth", "best_total.pt"),
    "best_regular": ("checkpoint_best_regular.pth", "best_regular.pth", "best_regular.pt"),
    "best": (
        "best.pt",
        "best.pth",
        "best.keras",
        "best.safetensors",
        "best_checkpoint.pth",
        "checkpoint_best_ema.pth",
        "checkpoint_best_total.pth",
    ),
    "last": ("last.pt", "last.pth", "last.keras", "last.ckpt", "checkpoint.pth"),
}

_AUTO_PRIORITY: tuple[str, ...] = (
    "checkpoint_best_ema.pth",
    "best.pt",
    "best.pth",
    "best.keras",
    "best.safetensors",
    "checkpoint_best_total.pth",
    "checkpoint_best_regular.pth",
    "best_checkpoint.pth",
    "last.pt",
    "last.pth",
    "checkpoint.pth",
)


@dataclass(frozen=True)
class ParsedTarget:
    """Parsed model retrieval target specification."""

    kind: str  # "registered", "run", "storage"
    name: str
    version: str | None = None


def parse_model_target(target: str) -> ParsedTarget:
    """Parse a model target string into a ``ParsedTarget``."""
    raw = target.strip()
    if not raw:
        raise ValueError("Model target cannot be empty.")

    lower = raw.lower()
    if lower.startswith(("storage:", "aruba:")):
        job_id = raw.split(":", 1)[1].strip()
        if not job_id:
            raise ValueError("Storage target must include a job ID, e.g. 'storage:<job_id>'.")
        return ParsedTarget(kind="storage", name=job_id)

    if lower.startswith("run:"):
        run_id = raw.split(":", 1)[1].strip()
        if not run_id:
            raise ValueError("Run target must include an MLflow run ID, e.g. 'run:<run_id>'.")
        return ParsedTarget(kind="run", name=run_id)

    if _RUN_ID_RE.match(raw):
        return ParsedTarget(kind="run", name=raw)

    if "@" in raw:
        model_name, ver = raw.rsplit("@", 1)
        model_name = model_name.strip()
        ver = ver.strip() or "latest"
        if not model_name:
            raise ValueError(f"Invalid registered model target: {target!r}")
        return ParsedTarget(kind="registered", name=model_name, version=ver)

    return ParsedTarget(kind="registered", name=raw, version="latest")


def _get_mlflow_client(client: Any | None = None) -> Any:
    if client is not None:
        return client
    import mlflow

    configure_mlflow_auth()
    return mlflow.MlflowClient()


def _pick_key_metric(metrics: dict[str, float]) -> tuple[str, float] | None:
    preferred_keys = (
        "val_loss",
        "metrics/ema_mask_map50",
        "metrics/mask_map50",
        "metrics/map50",
        "metrics/mAP50_B",
        "metrics/mAP50_M",
        "metrics/bbox_map50",
        "val_accuracy",
    )
    for key in preferred_keys:
        if key in metrics:
            return key, float(metrics[key])
    for key, val in sorted(metrics.items()):
        if isinstance(val, (int, float)):
            return key, float(val)
    return None


def list_remote_models(
    *,
    experiment_name: str | None = None,
    include_runs: bool = False,
    tag_filter: dict[str, str] | None = None,
    limit: int = 20,
    client: Any | None = None,
) -> dict[str, Any]:
    """List registered MLflow models (with latest version & key metric) and optional recent runs."""
    mlflow_client = _get_mlflow_client(client)
    models_out: list[dict[str, Any]] = []
    fetch_limit = max(50, min(200, int(limit) * 3)) if tag_filter else max(1, min(100, int(limit)))

    try:
        reg_models = mlflow_client.search_registered_models(max_results=fetch_limit)
    except Exception as exc:
        logger.warning("Could not query MLflow registered models: %s", exc)
        reg_models = []

    for rm in reg_models:
        versions = sorted(
            list(getattr(rm, "latest_versions", []) or []),
            key=lambda v: int(getattr(v, "version", 0) or 0),
            reverse=True,
        )
        if not versions:
            try:
                versions = sorted(
                    list(mlflow_client.search_model_versions(f"name='{rm.name}'")),
                    key=lambda v: int(getattr(v, "version", 0) or 0),
                    reverse=True,
                )
            except Exception:
                versions = []

        latest = versions[0] if versions else None
        run_id = getattr(latest, "run_id", None) if latest else None
        metric_summary = ""
        run_tags: dict[str, Any] = {}
        if run_id:
            try:
                run = mlflow_client.get_run(run_id)
                run_tags = dict(run.data.tags or {})
                picked = _pick_key_metric(dict(run.data.metrics or {}))
                if picked:
                    metric_summary = f"{picked[0]}={picked[1]:.4f}"
            except Exception:
                pass

        if tag_filter and any(
            str(run_tags.get(k, "")).lower() != v.lower() for k, v in tag_filter.items()
        ):
            continue

        models_out.append(
            {
                "name": rm.name,
                "latest_version": str(getattr(latest, "version", "-")) if latest else "-",
                "run_id": run_id or "",
                "status": str(getattr(latest, "status", "")) if latest else "",
                "key_metric": metric_summary,
                "tags": run_tags,
            }
        )
        if len(models_out) >= max(1, int(limit)):
            break

    runs_out: list[dict[str, Any]] = []
    if include_runs:
        try:
            exps = []
            if experiment_name:
                exp = mlflow_client.get_experiment_by_name(experiment_name)
                if exp:
                    exps = [exp]
            else:
                exps = list(mlflow_client.search_experiments())
            exp_ids = [
                e.experiment_id
                for e in exps
                if getattr(e, "lifecycle_stage", "active") == "active"
            ]
            if exp_ids:
                runs = mlflow_client.search_runs(
                    experiment_ids=exp_ids,
                    order_by=["attributes.start_time DESC"],
                    max_results=fetch_limit,
                )
                for r in runs:
                    r_tags = dict(r.data.tags or {})
                    if tag_filter and any(
                        str(r_tags.get(k, "")).lower() != v.lower()
                        for k, v in tag_filter.items()
                    ):
                        continue
                    picked = _pick_key_metric(dict(r.data.metrics or {}))
                    runs_out.append(
                        {
                            "run_id": r.info.run_id,
                            "run_name": r.info.run_name or "",
                            "status": r.info.status,
                            "key_metric": f"{picked[0]}={picked[1]:.4f}" if picked else "",
                            "tags": r_tags,
                        }
                    )
                    if len(runs_out) >= max(1, int(limit)):
                        break
        except Exception as exc:
            logger.warning("Could not query MLflow runs: %s", exc)

    return {"registered_models": models_out, "runs": runs_out}


def _select_weight_artifacts(artifact_paths: list[str], variant: str) -> list[str]:
    weight_files = [
        p for p in artifact_paths if p.lower().endswith(WEIGHT_EXTENSIONS)
    ]
    if not weight_files:
        return []

    req = (variant or "auto").strip().lower()
    if req == "all":
        return sorted(weight_files)

    by_basename = {os.path.basename(p).lower(): p for p in weight_files}

    if req in _VARIANT_FILENAMES:
        for candidate in _VARIANT_FILENAMES[req]:
            if candidate in by_basename:
                return [by_basename[candidate]]
        for base, full in by_basename.items():
            if req in base:
                return [full]
        raise FileNotFoundError(
            f"Requested weight variant '{variant}' not found. Available: {sorted(by_basename.keys())}"
        )

    if req == "auto":
        for candidate in _AUTO_PRIORITY:
            if candidate in by_basename:
                return [by_basename[candidate]]
        return [sorted(weight_files)[0]]

    for base, full in by_basename.items():
        if req == base or req in base:
            return [full]

    raise FileNotFoundError(
        f"Requested weight variant '{variant}' not found. Available: {sorted(by_basename.keys())}"
    )


def _walk_run_artifacts(mlflow_client: Any, run_id: str, prefix: str = "") -> list[str]:
    files: list[str] = []
    try:
        entries = mlflow_client.list_artifacts(run_id, path=prefix or None)
    except Exception:
        return files
    for entry in entries:
        if getattr(entry, "is_dir", False):
            files.extend(_walk_run_artifacts(mlflow_client, run_id, entry.path))
        else:
            files.append(entry.path)
    return files


def _safe_slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", text).strip("_") or "model"


def _pull_from_mlflow(
    parsed: ParsedTarget,
    *,
    output_dir: Path | None,
    variant: str,
    include_plots: bool,
    client: Any | None,
) -> dict[str, Any]:
    mlflow_client = _get_mlflow_client(client)

    model_name: str | None = None
    model_version: str | None = None
    run_id: str

    if parsed.kind == "registered":
        model_name = parsed.name
        versions = sorted(
            list(mlflow_client.search_model_versions(f"name='{model_name}'")),
            key=lambda v: int(getattr(v, "version", 0) or 0),
            reverse=True,
        )
        if not versions:
            raise FileNotFoundError(f"No versions found for registered MLflow model '{model_name}'.")
        if parsed.version and parsed.version.lower() != "latest":
            matched = [v for v in versions if str(v.version) == str(parsed.version)]
            if not matched:
                available = [str(v.version) for v in versions]
                raise FileNotFoundError(
                    f"Version '{parsed.version}' not found for '{model_name}'. Available: {available}"
                )
            chosen = matched[0]
        else:
            chosen = versions[0]
        model_version = str(chosen.version)
        run_id = str(chosen.run_id)
        folder_name = _safe_slug(f"{model_name}_v{model_version}")
    else:
        run_id = parsed.name
        folder_name = _safe_slug(f"run_{run_id[:12]}")

    run = mlflow_client.get_run(run_id)
    run_name = run.info.run_name or run_id
    params = dict(run.data.params or {})
    metrics = dict(run.data.metrics or {})
    tags = dict(run.data.tags or {})

    if parsed.kind == "run" and run.info.run_name:
        folder_name = _safe_slug(run.info.run_name)

    dest_dir = (output_dir or (Path("pulled_models") / folder_name)).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)

    all_artifacts = _walk_run_artifacts(mlflow_client, run_id)
    weight_candidates = [
        p
        for p in all_artifacts
        if p.startswith(("weights/", "checkpoints/")) or p.lower().endswith(WEIGHT_EXTENSIONS)
    ]
    selected_weights = _select_weight_artifacts(weight_candidates, variant)

    downloaded_weights: list[str] = []
    for art_path in selected_weights:
        local_tmp = Path(mlflow_client.download_artifacts(run_id, art_path, str(dest_dir)))
        flat_dest = dest_dir / local_tmp.name
        if local_tmp.resolve() != flat_dest.resolve():
            shutil.move(str(local_tmp), str(flat_dest))
        downloaded_weights.append(str(flat_dest))

    if not downloaded_weights:
        raise FileNotFoundError(
            f"No weight files found in MLflow run '{run_id}'. Available artifacts: {all_artifacts}"
        )

    config_files: list[str] = []
    for cfg_art in all_artifacts:
        base = os.path.basename(cfg_art).lower()
        if cfg_art.startswith(("config/", "dataset/")) or base in (
            "data.yaml",
            "hparams.yaml",
            "args.yaml",
            "metrics.json",
            "config_resolved.yaml",
        ):
            dl_cfg = Path(mlflow_client.download_artifacts(run_id, cfg_art, str(dest_dir)))
            config_files.append(str(dl_cfg))

    plot_files: list[str] = []
    if include_plots:
        for p_art in [p for p in all_artifacts if p.startswith("plots/")]:
            dl_plot = Path(mlflow_client.download_artifacts(run_id, p_art, str(dest_dir)))
            plot_files.append(str(dl_plot))

    metadata: dict[str, Any] = {
        "source": "mlflow",
        "target": f"{model_name}@{model_version}" if model_name else f"run:{run_id}",
        "model_name": model_name,
        "model_version": model_version,
        "run_id": run_id,
        "run_name": run_name,
        "output_dir": str(dest_dir),
        "primary_weight": downloaded_weights[0],
        "weights": downloaded_weights,
        "config_files": config_files,
        "plot_files": plot_files,
        "params": params,
        "metrics": metrics,
        "tags": tags,
        "pulled_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (dest_dir / "model_metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return metadata


def _pull_from_storage(
    parsed: ParsedTarget,
    *,
    output_dir: Path | None,
    variant: str,
    storage: StorageBackend,
    prefixes: tuple[str, ...] = ("runs", "checkpoints"),
) -> dict[str, Any]:
    job_id = parsed.name
    remote_files: list[str] = []
    seen: set[str] = set()

    for root_prefix in prefixes:
        job_prefix = f"{root_prefix.strip('/')}/{job_id}"
        entries = storage.list_entries(job_prefix)
        subdirs: list[str] = []
        for entry in entries:
            name = str(entry.get("name") or "")
            if not name:
                continue
            full = f"{job_prefix}/{name}"
            if entry.get("is_dir"):
                subdirs.append(full)
            elif full not in seen:
                seen.add(full)
                remote_files.append(full)

        # Probe one level deeper (e.g. checkpoints/, weights/, train/weights/)
        for sub in subdirs:
            for child in storage.list_entries(sub):
                cname = str(child.get("name") or "")
                if not cname:
                    continue
                cfull = f"{sub}/{cname}"
                if not child.get("is_dir") and cfull not in seen:
                    seen.add(cfull)
                    remote_files.append(cfull)

    selected_weights = _select_weight_artifacts(remote_files, variant)
    if not selected_weights:
        raise FileNotFoundError(
            f"No checkpoints found on storage for job '{job_id}'. Found: {remote_files}"
        )

    dest_dir = (output_dir or (Path("pulled_models") / _safe_slug(job_id))).resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)

    downloaded_weights: list[str] = []
    for key in selected_weights:
        local_dest = dest_dir / os.path.basename(key)
        storage.download_file(key, local_dest)
        downloaded_weights.append(str(local_dest))

    config_files: list[str] = []
    for key in remote_files:
        base = os.path.basename(key).lower()
        if base in (
            "data.yaml",
            "hparams.yaml",
            "args.yaml",
            "metrics.json",
            "resume_state.json",
            "config_resolved.yaml",
        ):
            local_dest = dest_dir / os.path.basename(key)
            storage.download_file(key, local_dest)
            config_files.append(str(local_dest))

    metadata: dict[str, Any] = {
        "source": "storage",
        "target": f"storage:{job_id}",
        "job_id": job_id,
        "output_dir": str(dest_dir),
        "primary_weight": downloaded_weights[0],
        "weights": downloaded_weights,
        "config_files": config_files,
        "pulled_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (dest_dir / "model_metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return metadata


def pull_remote_model(
    target: str,
    *,
    output_dir: str | Path | None = None,
    variant: str = "auto",
    include_plots: bool = False,
    storage: StorageBackend | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Pull a remotely trained model together with its metadata and config files."""
    parsed = parse_model_target(target)
    dest = Path(output_dir) if output_dir else None

    if parsed.kind == "storage":
        if storage is None:
            raise RuntimeError(
                "A StorageBackend (Hub HTTPS or FTP) is required to pull 'storage:<job_id>'."
            )
        runs_p = os.environ.get("STORAGE_RUNS_PREFIX", "runs")
        ckpt_p = os.environ.get("STORAGE_CHECKPOINTS_PREFIX", "checkpoints")
        return _pull_from_storage(
            parsed,
            output_dir=dest,
            variant=variant,
            storage=storage,
            prefixes=(runs_p, ckpt_p),
        )

    return _pull_from_mlflow(
        parsed,
        output_dir=dest,
        variant=variant,
        include_plots=include_plots,
        client=client,
    )
