# Storage, Datasets & MLflow Subsystem Context

Covers `src/modelshub/storage/`, `src/modelshub/datasets/`, and `src/modelshub/mlflow/`.

## Core Design & Invariants

1. **Path Sanitization (`sanitize_remote_path` & `normalize_posix_path`):**
   - Every remote key MUST pass `sanitize_remote_path()` before touching local disk, FTPS, or HTTP URLs.
   - Blocks NUL bytes, drive colons (`:`), `.` and `..` traversal, and normalizes Windows backslashes (`\`) to POSIX `/`.
2. **Storage Backends (`storage/backends.py`):**
   - `StorageBackend` ABC: `upload_file`, `download_file(expected_sha256=...)`, `upload_bytes`, `download_bytes`, `upload_stream`, `stream_download`, `exists`, `get_size`, `list_files`, `list_entries`, `delete_file`, `delete_recursive`, `list_root_entries`, `ensure_dir`.
   - `LocalDirBackend`: Atomic `.part` + `os.replace` writes; used in tests and local dev.
   - `FTPStorageBackend` (aliased as `ArubaFTPBackend`): Explicit FTPS (`FTP_TLS` + `PROT P`) or plain FTP, passive mode (`set_pasv(True)`), step-by-step `_chdir_or_create`, atomic `STOR <name>.part` → `rename`, MLSD with NLST fallback for `list_entries`, recursive delete, and threaded `stream_download` (bounded queue, 1 MiB chunks).
   - `HubHTTPSBackend`:
     - **Split Read/Write:** If `public_base_url` is set, tries direct HTTPS `GET` from `<public_base_url>/<key>` with SHA-256 verification, falling back seamlessly to the Hub bridge on non-200, network error, or digest mismatch.
     - **Resumable Adaptive Range Downloads:** Probes `HEAD` for `Accept-Ranges: bytes` + `Content-Length`, downloads in bounded `16 MiB` windows (halving down to `2 MiB` on stalls), resets stall counter on forward progress, and commits atomically via `.part` + `os.replace`.
3. **Zero-Disk Streaming (`storage/streaming.py`):**
   - `_QueueStreamReader`: Bounded RAM queue (`max_chunks=8`) bridging FastAPI's async `request.stream()` to synchronous `FTPStorageBackend.upload_stream()` in a worker thread with zero local temp disk usage.
4. **SSD Archive Cache (`storage/cache.py`):**
   - `ArchiveCache` caches immutable archives (`.tar.gz`, `.tgz`, `.parquet`) under configured prefixes (`datasets/`, `splits/`, `feature-packs/`) or containing `/batches/` or `/snapshots/`.
   - Non-cacheable files (MLflow artifacts, checkpoints, configs) bypass SSD cache and stream zero-disk.
5. **Layered-Batch `DatasetRegistry` (`datasets/registry.py`):**
   - Layout: `<datasets_prefix>/<name>/{manifest.json, batches/<batch>.tar.gz, snapshots/<ver>__<cfg_hash>.tar.gz}`.
   - Supports `init_dataset`, `add_batch`, `replace_batch`, `publish_replacement`, `resolve_spec`, `materialize_dataset` (hybrid delta reusing verified local mirrors like `/kaggle/input/*` or Google Drive), and `upload_staged_snapshot`.
   - Always blocks Tar-Slip in `extract_tar_gz_safely`.
6. **MLflow Integration (`mlflow/`):**
   - `artifact_plugin.py`: `ModelsHubArtifactRepository` registered for `modelshub://`, `aruba://`, and `womodels://`. Talks to Hub over HTTP(S) (`HUB_URL` + `HUB_SERVICE_TOKEN` or `HUB_API_TOKEN`) so MLflow uses zero permanent disk.
   - `auth.py`: Basic Access Key, Bearer, OAuth2 `client_credentials` background refresher, HTML OIDC redirect preflight check, and smoke test.
   - `model_puller.py`: Pulls weights + metadata from MLflow Registry (`name@version`), MLflow Run IDs (`run:<id>` / 32-hex), or Hub/FTP checkpoints (`storage:<job_id>` / `aruba:<job_id>`).
