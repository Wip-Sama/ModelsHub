# ModelsHub Experiment Contract

ModelsHub decouples ML code from infrastructure. Target ML repositories do **not** need to import `modelshub` inside training code.

## 1. Standard Contract Mode (`runner_mode="contract"`)

The cloud runner invokes:

```bash
python -m <entrypoint> \
  --config <repo-relative-config> \
  --data-dir <materialized-data-dir> \
  --output-dir <output-dir> \
  --max-runtime-minutes <minutes> \
  [--resume-from <local-checkpoint>] \
  [--resume-run-id <mlflow-run-id>]
```

Standard outputs under `<output-dir>/` are automatically uploaded & registered in `finally:`:
- `checkpoints/` (or `weights/`): `.pt`, `.pth`, `.ckpt`, `.onnx`, `.keras`, `.h5`, `.safetensors`
- `metrics.json`: `{"metrics": {"val_loss": 0.03, ...}, "history": [{"epoch": 1, "val_loss": 0.1, ...}]}`
- `resume_state.json`: optional resume metadata
- `eval_predictions.json`: optional benchmark predictions rendered dynamically by `EvalPanelRegistry`:
  - **`"schema": "timeseries_overlay"`** (also auto-detected if `"simulations"` is present):
    `{"schema": "timeseries_overlay", "simulations": [{"id_sim": 1, "r_ext": 290, "time": [...], "true_A": [...], "pred_A": [...]}]}`
  - **`"schema": "detection_metrics"`** (YOLO / RT-DETR / RF-DETR):
    `{"schema": "detection_metrics", "classes": [{"name": "bubble", "ap50": 0.91, "ap50_95": 0.68}], "pr_curve": [{"recall": 0.5, "precision": 0.94}], "confusion_matrix": {"labels": ["bg", "bubble"], "matrix": [[90, 2], [3, 88]]}}`
  - **`"schema": "classification_confusion"`**:
    `{"schema": "classification_confusion", "confusion_matrix": {"labels": ["cat", "dog"], "matrix": [[45, 5], [3, 47]]}}`

## 2. Layered-Batch Dataset Mode (`runner_mode="dataset"`)

When `--dataset <name>@<version>` is passed, the runner uses `DatasetRegistry` to:
1. Reuse matching staged snapshots or local mirror batches (`/kaggle/input/*`, Google Drive `--gdrive-cache-dir`).
2. Download only missing/updated batches with SHA-256 verification.
3. Export `MODELSHUB_DATASET_META_JSON` (and legacy `WOMODELS_DATASET_META_JSON`) and pass the materialized directory via `--data-dir`.

## 3. Environment Variables Injected by Runner

- `MODELSHUB_JOB_ID`, `MODELSHUB_SPLIT_HASH`, `MODELSHUB_FEATURE_PACK`
- `HUB_STATUS_FILE`: optional JSON file written by training code (`{"epoch": 5, "total_epochs": 50, "latest_metrics": {...}}`) polled every 30s by the runner's heartbeat thread
- `MLFLOW_TRACKING_URI`, `MLFLOW_TRACKING_USERNAME`, `MLFLOW_TRACKING_PASSWORD`, `MLFLOW_EXPERIMENT_NAME`
- `KAGGLE_INPUT_DIR` (when `/kaggle/input` exists)
