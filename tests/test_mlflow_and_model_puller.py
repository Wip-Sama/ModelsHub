"""Tests for MLflow artifact URI parsing, auth helpers, and model puller."""

from __future__ import annotations

from pathlib import Path

import pytest

from modelshub.mlflow.auth import (
    MLflowAuthError,
    configure_mlflow_auth,
    load_dotenv_file,
    resolve_tracking_uri,
)
from modelshub.mlflow.model_puller import parse_model_target, pull_remote_model
from modelshub.storage.backends import LocalDirBackend


def test_parse_model_target_variants() -> None:
    t1 = parse_model_target("my-model@2")
    assert (t1.kind, t1.name, t1.version) == ("registered", "my-model", "2")

    t2 = parse_model_target("my-model")
    assert (t2.kind, t2.name, t2.version) == ("registered", "my-model", "latest")

    hex32 = "a" * 32
    t3 = parse_model_target(hex32)
    assert (t3.kind, t3.name) == ("run", hex32)

    t4 = parse_model_target("run:abc123")
    assert (t4.kind, t4.name) == ("run", "abc123")

    t5 = parse_model_target("storage:kaggle-2026-abc")
    assert (t5.kind, t5.name) == ("storage", "kaggle-2026-abc")

    t6 = parse_model_target("aruba:colab-2026-xyz")
    assert (t6.kind, t6.name) == ("storage", "colab-2026-xyz")


def test_pull_remote_model_from_storage(tmp_path: Path) -> None:
    storage = LocalDirBackend(tmp_path / "remote")
    storage.upload_bytes(b"best-weights", "runs/job-123/checkpoints/best.pt")
    storage.upload_bytes(b"last-weights", "runs/job-123/checkpoints/last.pt")
    storage.upload_bytes(b'{"val_loss": 0.1}', "runs/job-123/metrics.json")

    out_dir = tmp_path / "pulled"
    meta = pull_remote_model("storage:job-123", output_dir=out_dir, variant="best", storage=storage)
    assert meta["source"] == "storage"
    assert Path(meta["primary_weight"]).name == "best.pt"
    assert Path(meta["primary_weight"]).read_bytes() == b"best-weights"
    assert (out_dir / "metrics.json").is_file()
    assert (out_dir / "model_metadata.json").is_file()


def test_mlflow_auth_and_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in (
        "MLFLOW_TRACKING_URI",
        "MLFLOW_TRACKING_USERNAME",
        "MLFLOW_TRACKING_PASSWORD",
        "MLFLOW_TRACKING_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        'MLFLOW_TRACKING_URI="https://mlflow.example.com/"\n'
        "MLFLOW_TRACKING_USERNAME=alice\n"
        "MLFLOW_TRACKING_PASSWORD=secret-key\n",
        encoding="utf-8",
    )
    loaded = load_dotenv_file(env_file)
    assert loaded["MLFLOW_TRACKING_USERNAME"] == "alice"

    uri, mode, refresher = configure_mlflow_auth(env_file=env_file)
    assert uri == "https://mlflow.example.com"
    assert mode == "basic"
    assert refresher is None

    with pytest.raises(MLflowAuthError):
        resolve_tracking_uri("./local_mlruns", allow_local=False)
