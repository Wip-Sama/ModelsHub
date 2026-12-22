"""Tests for layered dataset browser routes and server-side MLflow Registry proxy."""

from __future__ import annotations

from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from modelshub.datasets.registry import DatasetRegistry
from modelshub.server.app import create_app
from modelshub.server.config import HubSettings


def test_datasets_list_and_detail_endpoints(tmp_path: Path) -> None:
    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "store"),
        hub_allow_dev_auth=True,
    )
    app = create_app(settings=settings)
    client = TestClient(app)

    reg = DatasetRegistry(app.state.storage, datasets_prefix="datasets")
    b0 = tmp_path / "b0"
    b0.mkdir()
    (b0 / "a.txt").write_text("hello", encoding="utf-8")
    reg.init_dataset("vision-ds", b0, batch_name="batch000_base", note="init")

    r_list = client.get("/api/datasets")
    assert r_list.status_code == 200
    ds_list = r_list.json()["datasets"]
    assert len(ds_list) == 1
    assert ds_list[0]["name"] == "vision-ds"
    assert ds_list[0]["latest"] == "v1"

    r_det = client.get("/api/datasets/vision-ds")
    assert r_det.status_code == 200
    det = r_det.json()
    assert det["latest"] == "v1"
    assert det["batches"]["batch000_base"]["cached_on_ssd"] is False


def test_mlflow_models_proxy_with_mock_transport(tmp_path: Path) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization", "").startswith("Basic ")
        if request.url.path.endswith("/registered-models/search"):
            return httpx.Response(
                200,
                json={
                    "registered_models": [
                        {
                            "name": "detector-v1",
                            "latest_versions": [{"version": "3", "run_id": "r123", "status": "READY"}],
                        }
                    ]
                },
            )
        if request.url.path.endswith("/experiments/search"):
            return httpx.Response(200, json={"experiments": [{"experiment_id": "1", "lifecycle_stage": "active"}]})
        if request.url.path.endswith("/runs/search"):
            return httpx.Response(
                200,
                json={
                    "runs": [
                        {
                            "info": {"run_id": "r123", "run_name": "yolo-run", "experiment_id": "1", "status": "FINISHED"},
                            "data": {"metrics": [{"key": "val_loss", "value": 0.1234}]},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "store"),
        hub_allow_dev_auth=True,
        mlflow_tracking_uri="https://mlflow.mock.local",
    )
    app = create_app(settings=settings)
    app.state.mlflow_http_client = httpx.Client(transport=httpx.MockTransport(_handler))
    client = TestClient(app)

    client.put("/api/credentials/mlflow", json={"username": "alice", "secret": "mlflow-access-key-xyz"})
    res = client.get("/api/mlflow/models?include_runs=true")
    assert res.status_code == 200
    body = res.json()
    assert body["registered_models"][0]["name"] == "detector-v1"
    assert body["registered_models"][0]["latest_version"] == "3"
    assert body["runs"][0]["key_metric"] == "val_loss=0.1234"
    assert "mlflow-access-key-xyz" not in res.text
