import os
import sys
from pathlib import Path
from types import SimpleNamespace

from modelshub.server.compute.kaggle import build_repo_checkout_snippet


def test_repo_checkout_adds_src_layout_to_pythonpath(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_dir = tmp_path / "project"
    (repo_dir / "src").mkdir(parents=True)
    monkeypatch.setenv("PYTHONPATH", "existing-path")
    calls: list[list[str]] = []
    fake_subprocess = SimpleNamespace(check_call=lambda command: calls.append(command))
    snippet = build_repo_checkout_snippet(str(repo_dir), "JOB")

    exec(
        snippet,
        {
            "JOB": {"branch": "main", "repo_url": ""},
            "os": os,
            "subprocess": fake_subprocess,
            "sys": sys,
        },
    )

    assert os.environ["PYTHONPATH"] == f"{repo_dir / 'src'}{os.pathsep}existing-path"
    assert calls == []


def test_repo_checkout_installs_project_cloud_requirements(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "project"
    repo_dir.mkdir()
    requirements = repo_dir / "requirements-cloud.txt"
    requirements.write_text("mlflow>=2.15.0\n", encoding="utf-8")
    calls: list[list[str]] = []
    fake_subprocess = SimpleNamespace(check_call=lambda command: calls.append(command))
    snippet = build_repo_checkout_snippet(str(repo_dir), "JOB")

    exec(
        snippet,
        {
            "JOB": {"branch": "main", "repo_url": ""},
            "os": os,
            "subprocess": fake_subprocess,
            "sys": sys,
        },
    )

    assert calls == [
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-q",
            "-r",
            str(requirements),
        ]
    ]
