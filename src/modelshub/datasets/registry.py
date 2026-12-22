"""Versioned, layered-batch dataset registry backed by FTP/FTPS, Hub HTTPS, or local storage.

Layout in storage:
    <datasets_prefix>/<dataset_name>/
    ├── manifest.json
    ├── batches/
    │   ├── batch000_base.tar.gz
    │   └── batch001_delta.tar.gz
    └── snapshots/
        └── v1__<config_hash>.tar.gz
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from modelshub.storage.backends import StorageBackend, sanitize_remote_path, sha256_file

try:
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        TextColumn,
        TimeRemainingColumn,
    )

    _HAS_RICH = True
except ImportError:  # pragma: no cover
    _HAS_RICH = False

logger = logging.getLogger(__name__)


def pack_directory_to_tar_gz(src_dir: str | Path, dest_tar_gz: str | Path) -> Path:
    """Pack ``src_dir`` into a deterministic gzipped tarball with progress reporting."""
    src = Path(src_dir).resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"Source directory not found: {src}")
    dest = Path(dest_tar_gz)
    dest.parent.mkdir(parents=True, exist_ok=True)

    items = sorted(src.rglob("*"))
    if _HAS_RICH:
        with (
            Progress(
                TextColumn("[bold yellow]{task.description}"),
                BarColumn(),
                MofNCompleteColumn(),
                TimeRemainingColumn(),
            ) as progress,
            tarfile.open(dest, "w:gz") as tar,
        ):
            task_id = progress.add_task(f"Packing {dest.name}", total=len(items))
            for item in items:
                tar.add(item, arcname=str(item.relative_to(src)))
                progress.update(task_id, advance=1)
    else:
        with tarfile.open(dest, "w:gz") as tar:
            for item in items:
                tar.add(item, arcname=str(item.relative_to(src)))
    return dest


def extract_tar_gz_safely(tar_path: str | Path, dest_dir: str | Path) -> Path:
    """Extract a ``.tar.gz`` archive while blocking Tar-Slip path traversal."""
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    with tarfile.open(tar_path, "r:gz") as tar:
        for member in tar.getmembers():
            member_path = (dest / member.name).resolve()
            if not str(member_path).startswith(str(dest)):
                raise ValueError(f"Unsafe archive entry blocked: {member.name!r}")
        try:
            tar.extractall(path=dest, filter="data")
        except TypeError:
            tar.extractall(path=dest)
    return dest


def _count_files(directory: Path) -> int:
    return sum(1 for p in directory.rglob("*") if p.is_file())


def _canonical_manifest_hash(manifest: dict[str, Any], version: str, batches: list[str]) -> str:
    batch_meta = manifest.get("batches", {})
    payload = {
        "dataset": manifest.get("dataset"),
        "version": version,
        "batches": [
            {"name": b, "sha256": batch_meta.get(b, {}).get("sha256", "")}
            for b in batches
        ],
    }
    raw = json.dumps(payload, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


class DatasetRegistry:
    """Manages versioned, incremental batch datasets and auto-cached staged snapshots."""

    def __init__(
        self,
        storage: StorageBackend,
        datasets_prefix: str | None = None,
    ) -> None:
        self.storage = storage
        raw_prefix = (
            datasets_prefix
            if datasets_prefix is not None
            else os.environ.get("STORAGE_DATASETS_PREFIX", "datasets")
        )
        self.datasets_prefix = (
            sanitize_remote_path(raw_prefix) if raw_prefix.strip("/") else "datasets"
        )

    def _manifest_key(self, dataset_name: str) -> str:
        clean = sanitize_remote_path(dataset_name)
        return f"{self.datasets_prefix}/{clean}/manifest.json"

    def _batch_key(self, dataset_name: str, batch_name: str) -> str:
        clean_ds = sanitize_remote_path(dataset_name)
        clean_b = sanitize_remote_path(batch_name)
        filename = clean_b if clean_b.endswith(".tar.gz") else f"{clean_b}.tar.gz"
        return f"{self.datasets_prefix}/{clean_ds}/batches/{filename}"

    def _snapshot_key(self, dataset_name: str, version: str, config_hash: str) -> str:
        clean_ds = sanitize_remote_path(dataset_name)
        return f"{self.datasets_prefix}/{clean_ds}/snapshots/{version}__{config_hash}.tar.gz"

    def load_manifest(self, dataset_name: str) -> dict[str, Any]:
        key = self._manifest_key(dataset_name)
        raw = self.storage.download_bytes(key)
        return json.loads(raw.decode("utf-8"))

    def save_manifest(self, dataset_name: str, manifest: dict[str, Any]) -> None:
        key = self._manifest_key(dataset_name)
        payload = json.dumps(manifest, indent=2, sort_keys=False).encode("utf-8")
        self.storage.upload_bytes(payload, key)

    def _upload_batch_dir(
        self,
        dataset_name: str,
        batch_name: str,
        local_dir: str | Path,
        note: str = "",
    ) -> dict[str, Any]:
        src = Path(local_dir).resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"Batch directory not found: {src}")

        with tempfile.TemporaryDirectory(prefix="modelshub_pack_") as tmp_dir:
            tar_path = Path(tmp_dir) / f"{batch_name}.tar.gz"
            logger.info("[1/3] Packing '%s' into %s...", src.name, tar_path.name)
            pack_directory_to_tar_gz(src, tar_path)
            size_bytes = tar_path.stat().st_size
            logger.info("[2/3] Computing SHA-256 (%.1f MB)...", size_bytes / (1024**2))
            digest = sha256_file(tar_path)
            remote_key = self._batch_key(dataset_name, batch_name)
            logger.info("[3/3] Uploading to '%s'...", remote_key)
            self.storage.upload_file(tar_path, remote_key)

        return {
            "remote_key": remote_key,
            "sha256": digest,
            "size_bytes": size_bytes,
            "file_count": _count_files(src),
            "note": note,
            "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    def _next_version_name(self, manifest: dict[str, Any]) -> str:
        versions = manifest.get("versions", {})
        max_num = 0
        for v in versions:
            if isinstance(v, str) and v.startswith("v") and v[1:].isdigit():
                max_num = max(max_num, int(v[1:]))
        return f"v{max_num + 1}"

    def init_dataset(
        self,
        dataset_name: str,
        local_dir: str | Path,
        batch_name: str = "batch000_base",
        note: str = "",
    ) -> dict[str, Any]:
        """Create a new versioned dataset (``v1``) with an initial base batch."""
        batch_info = self._upload_batch_dir(dataset_name, batch_name, local_dir, note=note)
        manifest: dict[str, Any] = {
            "dataset": dataset_name,
            "latest": "v1",
            "batches": {batch_name: batch_info},
            "versions": {
                "v1": {
                    "batches": [batch_name],
                    "note": note or "Initial dataset version",
                    "created_utc": batch_info["created_utc"],
                }
            },
        }
        self.save_manifest(dataset_name, manifest)
        logger.info("Initialized dataset '%s@v1' with batch '%s'.", dataset_name, batch_name)
        return manifest

    def add_batch(
        self,
        dataset_name: str,
        local_dir: str | Path,
        batch_name: str,
        note: str = "",
        base_version: str = "latest",
    ) -> dict[str, Any]:
        """Upload ONLY a new incremental batch and layer it onto ``base_version`` as ``v{N+1}``."""
        manifest = self.load_manifest(dataset_name)
        resolved_base = manifest["latest"] if base_version == "latest" else base_version
        if resolved_base not in manifest.get("versions", {}):
            raise KeyError(f"Base version '{resolved_base}' not found in dataset '{dataset_name}'.")

        batch_info = self._upload_batch_dir(dataset_name, batch_name, local_dir, note=note)
        manifest["batches"][batch_name] = batch_info

        prev_batches = list(manifest["versions"][resolved_base]["batches"])
        new_batches = [b for b in prev_batches if b != batch_name] + [batch_name]
        next_v = self._next_version_name(manifest)
        manifest["versions"][next_v] = {
            "batches": new_batches,
            "note": note or f"Added batch {batch_name}",
            "created_utc": batch_info["created_utc"],
        }
        manifest["latest"] = next_v
        self.save_manifest(dataset_name, manifest)
        logger.info(
            "Added batch '%s' to '%s' -> new version '%s' (batches: %s).",
            batch_name,
            dataset_name,
            next_v,
            new_batches,
        )
        return manifest

    def replace_batch(
        self,
        dataset_name: str,
        old_batch_name: str,
        local_dir: str | Path,
        new_batch_name: str | None = None,
        note: str = "",
        base_version: str = "latest",
    ) -> dict[str, Any]:
        """Replace one batch in a new version while preserving older versions intact."""
        manifest = self.load_manifest(dataset_name)
        resolved_base = manifest["latest"] if base_version == "latest" else base_version
        prev_batches = list(manifest["versions"][resolved_base]["batches"])
        if old_batch_name not in prev_batches:
            raise KeyError(
                f"Batch '{old_batch_name}' is not in {dataset_name}@{resolved_base} ({prev_batches})."
            )

        target_batch = new_batch_name or f"{old_batch_name}_r{len(manifest['versions']) + 1}"
        batch_info = self._upload_batch_dir(dataset_name, target_batch, local_dir, note=note)
        manifest["batches"][target_batch] = batch_info

        new_batches = [target_batch if b == old_batch_name else b for b in prev_batches]
        next_v = self._next_version_name(manifest)
        manifest["versions"][next_v] = {
            "batches": new_batches,
            "note": note or f"Replaced {old_batch_name} with {target_batch}",
            "created_utc": batch_info["created_utc"],
        }
        manifest["latest"] = next_v
        self.save_manifest(dataset_name, manifest)
        logger.info("Replaced '%s' -> '%s' in '%s@%s'.", old_batch_name, target_batch, dataset_name, next_v)
        return manifest

    def publish_replacement(
        self,
        dataset_name: str,
        local_dir: str | Path,
        batch_name: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Publish a brand-new standalone dataset version replacing all prior batches."""
        if self.storage.exists(self._manifest_key(dataset_name)):
            manifest = self.load_manifest(dataset_name)
            next_v = self._next_version_name(manifest)
            target_batch = batch_name or f"{next_v}_full"
            batch_info = self._upload_batch_dir(dataset_name, target_batch, local_dir, note=note)
            manifest["batches"][target_batch] = batch_info
            manifest["versions"][next_v] = {
                "batches": [target_batch],
                "note": note or f"Full dataset replacement ({next_v})",
                "created_utc": batch_info["created_utc"],
            }
            manifest["latest"] = next_v
            self.save_manifest(dataset_name, manifest)
            logger.info("Published full replacement '%s@%s'.", dataset_name, next_v)
            return manifest
        return self.init_dataset(
            dataset_name,
            local_dir,
            batch_name=batch_name or "batch000_base",
            note=note,
        )

    def resolve_spec(
        self,
        dataset_spec: str,
        explicit_batches: list[str] | None = None,
    ) -> dict[str, Any]:
        """Resolve ``name@version`` (or ``name`` -> ``latest``) against ``manifest.json``."""
        if "@" in dataset_spec:
            ds_name, req_version = dataset_spec.split("@", 1)
        else:
            ds_name, req_version = dataset_spec, "latest"

        manifest = self.load_manifest(ds_name)
        version = manifest["latest"] if req_version == "latest" else req_version
        if explicit_batches:
            batches = list(explicit_batches)
            version_label = f"custom_{len(batches)}b"
        else:
            if version not in manifest.get("versions", {}):
                raise KeyError(
                    f"Version '{version}' not found for dataset '{ds_name}'. "
                    f"Available: {list(manifest.get('versions', {}).keys())}"
                )
            batches = list(manifest["versions"][version]["batches"])
            version_label = version

        manifest_sha = _canonical_manifest_hash(manifest, version_label, batches)
        return {
            "dataset": ds_name,
            "version": version_label,
            "batches": batches,
            "manifest_sha256": manifest_sha,
            "manifest": manifest,
        }

    @staticmethod
    def _find_local_batch_source(
        batch_name: str,
        expected_sha: str | None,
        manifest_sha: str,
        mirror_dirs: list[Path],
    ) -> tuple[str, Path] | None:
        """Search local mirror dirs (e.g. ``/kaggle/input/<slug>`` or Google Drive) for a batch."""
        for root in mirror_dirs:
            if not root.is_dir():
                continue

            for cand_tar in (
                root / "batches" / f"{batch_name}.tar.gz",
                root / f"{batch_name}.tar.gz",
            ):
                if cand_tar.is_file():
                    if not expected_sha or sha256_file(cand_tar) == expected_sha:
                        return ("archive", cand_tar)
                    logger.warning(
                        "Local mirror archive '%s' SHA-256 mismatch; falling back to Hub.",
                        cand_tar,
                    )

            for idx_parent in (root, root / "raw_batches"):
                cand_dir = idx_parent / batch_name
                if not cand_dir.is_dir():
                    continue
                sha_marker = cand_dir / ".batch_sha256"
                if expected_sha and sha_marker.is_file():
                    try:
                        if sha_marker.read_text(encoding="utf-8").strip() == expected_sha:
                            return ("dir", cand_dir)
                    except OSError:
                        pass
                idx_file = idx_parent / "batches_index.json"
                if idx_file.is_file():
                    try:
                        idx_data = json.loads(idx_file.read_text(encoding="utf-8"))
                        if idx_data.get("manifest_sha256") == manifest_sha:
                            return ("dir", cand_dir)
                    except (OSError, json.JSONDecodeError):
                        pass
        return None

    def materialize_dataset(
        self,
        dataset_spec: str,
        dest_dir: str | Path,
        config_hash: str | None = None,
        explicit_batches: list[str] | None = None,
        local_mirror_dirs: list[str | Path] | None = None,
        write_mirror_dir: str | Path | None = None,
    ) -> tuple[str, bool, dict[str, Any]]:
        """Download and prepare a dataset for training, optionally reusing local platform mirrors."""
        resolved = self.resolve_spec(dataset_spec, explicit_batches=explicit_batches)
        ds_name = resolved["dataset"]
        version = resolved["version"]
        batches = resolved["batches"]
        manifest = resolved["manifest"]
        manifest_sha = resolved["manifest_sha256"]
        dest = Path(dest_dir).resolve()
        dest.mkdir(parents=True, exist_ok=True)

        mirrors: list[Path] = []
        for raw_m in local_mirror_dirs or []:
            p = Path(raw_m).expanduser()
            if p.is_dir() and p not in mirrors:
                mirrors.append(p)
        write_mirror: Path | None = Path(write_mirror_dir).expanduser() if write_mirror_dir else None
        if write_mirror is not None and write_mirror.is_dir() and write_mirror not in mirrors:
            mirrors.append(write_mirror)

        meta = {
            "dataset.name": ds_name,
            "dataset.version": version,
            "dataset.batches": ",".join(batches),
            "dataset.manifest_sha256": manifest_sha,
        }

        # 1a. Local mirror pre-staged snapshot
        if config_hash and not explicit_batches and mirrors:
            for mirror in mirrors:
                for meta_name in (".modelshub_snapshot_meta.json", ".womodels_snapshot_meta.json"):
                    snap_meta_file = mirror / meta_name
                    snap_yaml = mirror / "data.yaml"
                    if snap_meta_file.is_file() and snap_yaml.is_file():
                        try:
                            smeta = json.loads(snap_meta_file.read_text(encoding="utf-8"))
                            if (
                                smeta.get("dataset") == ds_name
                                and smeta.get("version") == version
                                and smeta.get("config_hash") == config_hash
                            ):
                                logger.info("Local platform mirror staged snapshot HIT: %s", snap_yaml)
                                meta["dataset.snapshot_hit"] = "true"
                                meta["dataset.mirror_hits"] = str(len(batches))
                                meta["dataset.hub_downloads"] = "0"
                                return str(snap_yaml), True, meta
                        except (OSError, json.JSONDecodeError):
                            pass

        # 1b. Remote auto-cached staged snapshot
        if config_hash and not explicit_batches:
            snap_key = self._snapshot_key(ds_name, version, config_hash)
            if self.storage.exists(snap_key):
                logger.info("Staged snapshot cache HIT: %s", snap_key)
                snap_dir = dest / "staged_snapshot"
                with tempfile.TemporaryDirectory(prefix="modelshub_snap_") as tmp_dir:
                    tar_local = Path(tmp_dir) / "snapshot.tar.gz"
                    self.storage.download_file(snap_key, tar_local)
                    extract_tar_gz_safely(tar_local, snap_dir)
                data_yaml = snap_dir / "data.yaml"
                if data_yaml.is_file():
                    meta["dataset.snapshot_hit"] = "true"
                    meta["dataset.mirror_hits"] = "0"
                    meta["dataset.hub_downloads"] = "1"
                    return str(data_yaml), True, meta

        # 2. Hybrid delta: reuse local mirror batches and download missing batches
        raw_root = dest / "raw_batches"
        raw_root.mkdir(parents=True, exist_ok=True)
        index_entries: list[dict[str, str]] = []
        mirror_hits = 0
        hub_downloads = 0

        with tempfile.TemporaryDirectory(prefix="modelshub_dl_") as tmp_dir:
            for b_name in batches:
                b_meta = manifest.get("batches", {}).get(b_name)
                if not b_meta:
                    raise KeyError(f"Batch '{b_name}' missing from manifest of '{ds_name}'.")
                remote_key = b_meta["remote_key"]
                expected_sha = b_meta.get("sha256")
                batch_out = raw_root / b_name

                local_hit = (
                    self._find_local_batch_source(b_name, expected_sha, manifest_sha, mirrors)
                    if mirrors
                    else None
                )
                if local_hit is not None:
                    kind, src_path = local_hit
                    mirror_hits += 1
                    if kind == "dir":
                        logger.info("Local mirror HIT (dir) for batch '%s': %s", b_name, src_path)
                        try:
                            os.symlink(src_path, batch_out, target_is_directory=True)
                        except OSError:
                            shutil.copytree(src_path, batch_out)
                    else:
                        logger.info("Local mirror HIT (archive) for batch '%s': %s", b_name, src_path)
                        extract_tar_gz_safely(src_path, batch_out)
                    index_entries.append({"name": b_name, "path": b_name})
                    continue

                tar_local = Path(tmp_dir) / f"{b_name}.tar.gz"
                self.storage.download_file(remote_key, tar_local, expected_sha256=expected_sha)
                hub_downloads += 1

                if write_mirror is not None:
                    try:
                        cache_batches = write_mirror / "batches"
                        cache_batches.mkdir(parents=True, exist_ok=True)
                        cache_dest = cache_batches / f"{b_name}.tar.gz"
                        cache_tmp = cache_dest.with_suffix(".gz.part")
                        shutil.copy2(tar_local, cache_tmp)
                        os.replace(cache_tmp, cache_dest)
                        logger.info("Cached batch '%s' to local write mirror: %s", b_name, cache_dest)
                    except OSError as exc:
                        logger.warning(
                            "Could not persist batch '%s' to write mirror %s: %s",
                            b_name,
                            write_mirror,
                            exc,
                        )

                extract_tar_gz_safely(tar_local, batch_out)
                if expected_sha:
                    try:
                        (batch_out / ".batch_sha256").write_text(expected_sha, encoding="utf-8")
                    except OSError:
                        pass
                index_entries.append({"name": b_name, "path": b_name})

        index_path = raw_root / "batches_index.json"
        index_path.write_text(
            json.dumps(
                {
                    "dataset": ds_name,
                    "version": version,
                    "manifest_sha256": manifest_sha,
                    "batches": index_entries,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        meta["dataset.snapshot_hit"] = "false"
        meta["dataset.mirror_hits"] = str(mirror_hits)
        meta["dataset.hub_downloads"] = str(hub_downloads)
        logger.info(
            "Materialized %d layered batch(es) for '%s@%s' at %s (mirror_hits=%d, hub_downloads=%d)",
            len(batches),
            ds_name,
            version,
            raw_root,
            mirror_hits,
            hub_downloads,
        )
        return str(raw_root), False, meta

    def upload_staged_snapshot(
        self,
        dataset_name: str,
        version: str,
        config_hash: str,
        staged_dir: str | Path,
    ) -> str:
        """Cache a staged dataset directory as a portable snapshot tarball on storage."""
        src = Path(staged_dir).resolve()
        data_yaml = src / "data.yaml"
        orig_yaml_text: str | None = None

        if data_yaml.is_file():
            orig_yaml_text = data_yaml.read_text(encoding="utf-8")
            parsed = yaml.safe_load(orig_yaml_text) or {}
            if isinstance(parsed, dict):
                parsed["path"] = "."
                data_yaml.write_text(
                    yaml.safe_dump(parsed, default_flow_style=False, sort_keys=False),
                    encoding="utf-8",
                )

        try:
            with tempfile.TemporaryDirectory(prefix="modelshub_snap_up_") as tmp_dir:
                tar_local = Path(tmp_dir) / f"{version}__{config_hash}.tar.gz"
                pack_directory_to_tar_gz(src, tar_local)
                snap_key = self._snapshot_key(dataset_name, version, config_hash)
                self.storage.upload_file(tar_local, snap_key)
                logger.info("Cached staged snapshot to %s", snap_key)
                return snap_key
        finally:
            if orig_yaml_text is not None:
                data_yaml.write_text(orig_yaml_text, encoding="utf-8")
