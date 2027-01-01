from pathlib import Path

import pytest

from modelshub.runner.run_experiment import _resolve_data_dir


def test_resolve_data_dir_uses_single_local_dataset_mount(tmp_path: Path) -> None:
    default_dir = tmp_path / "work"
    mount = tmp_path / "kaggle-input"
    mount.mkdir()

    assert _resolve_data_dir(default_dir, [str(mount)]) == mount


def test_resolve_data_dir_uses_default_without_dataset_mount(tmp_path: Path) -> None:
    default_dir = tmp_path / "work"

    assert _resolve_data_dir(default_dir, []) == default_dir


def test_resolve_data_dir_prefers_materialized_hub_dataset(tmp_path: Path) -> None:
    default_dir = tmp_path / "work"
    mount = tmp_path / "kaggle-input"
    materialized = tmp_path / "materialized"
    mount.mkdir()
    materialized.mkdir()

    assert _resolve_data_dir(default_dir, [str(mount)], materialized) == materialized


def test_resolve_data_dir_rejects_ambiguous_mounts(tmp_path: Path) -> None:
    mounts = [tmp_path / "dataset-a", tmp_path / "dataset-b"]
    for mount in mounts:
        mount.mkdir()

    with pytest.raises(RuntimeError, match="Multiple local dataset mounts"):
        _resolve_data_dir(tmp_path / "work", [str(mount) for mount in mounts])


def test_resolve_data_dir_rejects_missing_mount(tmp_path: Path) -> None:
    missing = tmp_path / "missing"

    with pytest.raises(RuntimeError, match="Configured local dataset mount does not exist"):
        _resolve_data_dir(tmp_path / "work", [str(missing)], kaggle_input_root=tmp_path / "no-kaggle")


def test_resolve_data_dir_finds_nested_kaggle_datasets_mount(tmp_path: Path) -> None:
    kaggle_root = tmp_path / "kaggle_input"
    nested = kaggle_root / "datasets" / "mariodandrea" / "simulated-chlamydomonas"
    nested.mkdir(parents=True)

    resolved = _resolve_data_dir(
        tmp_path / "work",
        ["/kaggle/input/simulated-chlamydomonas"],
        kaggle_input_root=kaggle_root,
    )
    assert resolved == nested
