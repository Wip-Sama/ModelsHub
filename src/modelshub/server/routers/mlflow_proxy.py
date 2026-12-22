"""Server-side MLflow REST proxy for browsing Registered Models and recent runs in the Web UI."""

from __future__ import annotations

import base64
import logging
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request

from modelshub.server.auth.deps import AuthContext, get_current_user, get_settings
from modelshub.server.compute.manager import JobManager
from modelshub.server.config import HubSettings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/mlflow", tags=["mlflow"])


def _build_mlflow_headers(creds: dict[str, Any] | None) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if not creds:
        return headers
    username = str(creds.get("username") or "").strip()
    secret = str(creds.get("secret") or "").strip()
    if username and secret:
        encoded = base64.b64encode(f"{username}:{secret}".encode()).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"
    elif secret:
        headers["Authorization"] = f"Bearer {secret}"
    return headers


def _pick_metric_summary(metrics: list[dict[str, Any]]) -> str:
    if not metrics:
        return ""
    by_key = {str(m.get("key")): m.get("value") for m in metrics if m.get("key") is not None}
    for pref in ("val_loss", "metrics/map50", "metrics/ema_mask_map50", "val_accuracy"):
        if pref in by_key and isinstance(by_key[pref], (int, float)):
            return f"{pref}={float(by_key[pref]):.4f}"
    for k, v in by_key.items():
        if isinstance(v, (int, float)):
            return f"{k}={float(v):.4f}"
    return ""


@router.get("/models")
def list_mlflow_models(
    request: Request,
    include_runs: bool = True,
    limit: int = 25,
    user: AuthContext = Depends(get_current_user),
    settings: HubSettings = Depends(get_settings),
) -> dict[str, Any]:
    """Query MLflow REST API server-side using the caller's stored MLflow credentials."""
    tracking_uri = settings.mlflow_tracking_uri.strip().rstrip("/")
    if not tracking_uri:
        return {
            "tracking_uri": "",
            "registered_models": [],
            "runs": [],
            "error": "MLFLOW_TRACKING_URI is not configured on the server.",
        }

    mgr: JobManager = request.app.state.job_manager
    creds = mgr.get_user_credential(user.user_id, "mlflow")
    headers = _build_mlflow_headers(creds)
    clamped = max(1, min(100, int(limit)))

    http_client: httpx.Client | None = getattr(request.app.state, "mlflow_http_client", None)
    owns_client = http_client is None
    client = http_client if http_client is not None else httpx.Client(timeout=15.0)

    registered_models: list[dict[str, Any]] = []
    runs_out: list[dict[str, Any]] = []
    error_msg: str | None = None

    try:
        r_models = client.get(
            f"{tracking_uri}/api/2.0/mlflow/registered-models/search",
            params={"max_results": clamped},
            headers=headers,
        )
        if r_models.status_code == 200:
            for rm in r_models.json().get("registered_models", []):
                latest_versions = sorted(
                    rm.get("latest_versions", []) or [],
                    key=lambda v: int(v.get("version", 0) or 0),
                    reverse=True,
                )
                latest = latest_versions[0] if latest_versions else {}
                run_id = str(latest.get("run_id") or "")
                registered_models.append(
                    {
                        "name": str(rm.get("name") or ""),
                        "latest_version": str(latest.get("version") or "-"),
                        "run_id": run_id,
                        "status": str(latest.get("status") or ""),
                        "key_metric": "",
                        "run_url": f"{tracking_uri}/#/models/{rm.get('name')}" if rm.get("name") else "",
                    }
                )
        else:
            error_msg = f"MLflow returned HTTP {r_models.status_code} querying registered models."

        if include_runs:
            r_exps = client.get(
                f"{tracking_uri}/api/2.0/mlflow/experiments/search",
                params={"max_results": 20},
                headers=headers,
            )
            if r_exps.status_code == 200:
                exp_ids = [
                    str(e["experiment_id"])
                    for e in r_exps.json().get("experiments", [])
                    if e.get("lifecycle_stage", "active") == "active"
                ]
                if exp_ids:
                    r_runs = client.post(
                        f"{tracking_uri}/api/2.0/mlflow/runs/search",
                        json={
                            "experiment_ids": exp_ids,
                            "max_results": clamped,
                            "order_by": ["attributes.start_time DESC"],
                        },
                        headers=headers,
                    )
                    if r_runs.status_code == 200:
                        for run in r_runs.json().get("runs", []):
                            info = run.get("info", {})
                            data = run.get("data", {})
                            rid = str(info.get("run_id") or "")
                            eid = str(info.get("experiment_id") or "")
                            runs_out.append(
                                {
                                    "run_id": rid,
                                    "run_name": str(info.get("run_name") or ""),
                                    "experiment_id": eid,
                                    "status": str(info.get("status") or ""),
                                    "key_metric": _pick_metric_summary(data.get("metrics", [])),
                                    "run_url": f"{tracking_uri}/#/experiments/{eid}/runs/{rid}"
                                    if rid and eid
                                    else "",
                                }
                            )
    except httpx.HTTPError as exc:
        logger.warning("MLflow proxy request failed: %s", exc)
        error_msg = f"Could not reach MLflow at {tracking_uri}: {exc}"
    finally:
        if owns_client:
            client.close()

    res: dict[str, Any] = {
        "tracking_uri": tracking_uri,
        "registered_models": registered_models,
        "runs": runs_out,
    }
    if error_msg:
        res["error"] = error_msg
    return res
