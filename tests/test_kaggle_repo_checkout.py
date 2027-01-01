import os
import sys
from base64 import b64encode
from pathlib import Path
from types import SimpleNamespace

from modelshub.server.compute.kaggle import KaggleDispatcher, build_repo_checkout_snippet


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


def test_repo_checkout_keeps_github_token_out_of_clone_command(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_url = "https://github.com/example/private.git"
    token = "token-for-test"
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_check_call(command: list[str], *, env: dict[str, str]) -> None:
        calls.append((command, env))

    monkeypatch.setenv("GITHUB_TOKEN", token)
    snippet = build_repo_checkout_snippet(str(tmp_path / "project"), "JOB")

    exec(
        snippet,
        {
            "JOB": {"branch": "feature", "repo_url": repo_url},
            "os": os,
            "subprocess": SimpleNamespace(check_call=fake_check_call),
            "sys": sys,
        },
    )

    command, git_env = calls[0]
    assert command == [
        "git",
        "clone",
        "--depth",
        "1",
        "-b",
        "feature",
        repo_url,
        str(tmp_path / "project"),
    ]
    assert token not in repr(command)
    assert git_env["GIT_CONFIG_VALUE_0"] == (
        "AUTHORIZATION: basic "
        + b64encode(f"x-access-token:{token}".encode()).decode()
    )
    assert "GITHUB_TOKEN" not in os.environ


def test_render_kernel_bundle_checks_nested_kaggle_dataset_mount(tmp_path: Path) -> None:
    dispatcher = KaggleDispatcher(tmp_path)
    bundle_dir = dispatcher.render_kernel_bundle(
        work_dir=tmp_path / "bundle",
        job={
            "id": "job-1",
            "config_path": "configs/kaggle-smoke.yaml",
            "kaggle_dataset_sources_json": '["mariodandrea/simulated-chlamydomonas"]',
        },
        slug="wipsama/algae-train-slot1",
        repo_url="https://github.com/bytestrick/algae-dynamics.git",
        hub_public_url="https://hub.example.com",
        bootstrap_ticket="ticket-1",
    )
    script = (bundle_dir / "train_kaggle.py").read_text(encoding="utf-8")
    assert "'/kaggle/input/datasets/' + _slug_s" in script
