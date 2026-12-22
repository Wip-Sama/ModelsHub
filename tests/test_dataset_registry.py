"""Tests for layered-batch DatasetRegistry and safe tarball extraction."""

from __future__ import annotations

import tarfile
from pathlib import Path

import pytest

from modelshub.datasets.registry import DatasetRegistry, extract_tar_gz_safely
from modelshub.storage.backends import LocalDirBackend


def test_dataset_registry_lifecycle_and_hybrid_mirror(tmp_path: Path) -> None:
    storage = LocalDirBackend(tmp_path / "remote")
    reg = DatasetRegistry(storage, datasets_prefix="datasets")

    b0 = tmp_path / "b0"
    b0.mkdir()
    (b0 / "img1.txt").write_text("one", encoding="utf-8")

    m1 = reg.init_dataset("demo-ds", b0, batch_name="batch000_base", note="v1 base")
    assert m1["latest"] == "v1"
    assert m1["versions"]["v1"]["batches"] == ["batch000_base"]

    b1 = tmp_path / "b1"
    b1.mkdir()
    (b1 / "img2.txt").write_text("two", encoding="utf-8")
    m2 = reg.add_batch("demo-ds", b1, batch_name="batch001_extra", note="add extra")
    assert m2["latest"] == "v2"
    assert m2["versions"]["v2"]["batches"] == ["batch000_base", "batch001_extra"]

    b1_fix = tmp_path / "b1_fix"
    b1_fix.mkdir()
    (b1_fix / "img2.txt").write_text("two-fixed", encoding="utf-8")
    m3 = reg.replace_batch("demo-ds", "batch001_extra", b1_fix, new_batch_name="batch001_v2")
    assert m3["latest"] == "v3"
    assert m3["versions"]["v3"]["batches"] == ["batch000_base", "batch001_v2"]

    # Materialize with write mirror, then verify second materialize hits local mirror (0 downloads)
    mirror_dir = tmp_path / "drive_cache"
    raw_root1, is_snap1, meta1 = reg.materialize_dataset(
        "demo-ds@v3",
        dest_dir=tmp_path / "mat1",
        write_mirror_dir=mirror_dir,
    )
    assert not is_snap1
    assert meta1["dataset.hub_downloads"] == "2"
    assert (Path(raw_root1) / "batch001_v2" / "img2.txt").read_text(encoding="utf-8") == "two-fixed"

    _, _, meta2 = reg.materialize_dataset(
        "demo-ds@v3",
        dest_dir=tmp_path / "mat2",
        local_mirror_dirs=[mirror_dir],
    )
    assert meta2["dataset.mirror_hits"] == "2"
    assert meta2["dataset.hub_downloads"] == "0"


def test_extract_tar_gz_blocks_tar_slip(tmp_path: Path) -> None:
    malicious_tar = tmp_path / "evil.tar.gz"
    payload = tmp_path / "p.txt"
    payload.write_text("bad", encoding="utf-8")
    with tarfile.open(malicious_tar, "w:gz") as tar:
        tar.add(payload, arcname="../escaped.txt")

    with pytest.raises(ValueError, match="Unsafe archive entry"):
        extract_tar_gz_safely(malicious_tar, tmp_path / "out")
