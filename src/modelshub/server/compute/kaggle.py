"""Per-user isolated Kaggle kernel dispatcher with multi-slot allocation."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


def build_repo_checkout_snippet(repo_dir: str, cfg_var: str) -> str:
    """Return a Python snippet cloning/fetching the target branch and ensuring ``modelshub`` is installed."""
    return (
        f"repo_dir = {repo_dir!r}\n"
        f"branch = {cfg_var}['branch']\n"
        f"repo_url = {cfg_var}['repo_url']\n"
        "import base64\n"
        "token = os.environ.pop('GITHUB_TOKEN', '')\n"
        "git_env = os.environ.copy()\n"
        "if token:\n"
        "    auth_header = base64.b64encode(f'x-access-token:{token}'.encode()).decode('ascii')\n"
        "    git_env['GIT_CONFIG_COUNT'] = '1'\n"
        "    git_env['GIT_CONFIG_KEY_0'] = 'http.https://github.com/.extraheader'\n"
        "    git_env['GIT_CONFIG_VALUE_0'] = 'AUTHORIZATION: basic ' + auth_header\n"
        "    token = ''\n"
        "print(f'Preparing repository {repo_url} (branch={branch}) in {repo_dir}...', flush=True)\n"
        "if repo_url:\n"
        "    if not os.path.isdir(repo_dir):\n"
        "        subprocess.check_call(['git', 'clone', '--depth', '1', '-b', branch, repo_url, repo_dir], env=git_env)\n"
        "    else:\n"
        "        subprocess.check_call(['git', '-C', repo_dir, 'fetch', '--depth', '1', repo_url, branch], env=git_env)\n"
        "        subprocess.check_call(['git', '-C', repo_dir, 'checkout', '-B', branch, 'FETCH_HEAD'])\n"
        "else:\n"
        "    os.makedirs(repo_dir, exist_ok=True)\n"
        "repo_src_dir = os.path.join(repo_dir, 'src')\n"
        "if os.path.isdir(repo_src_dir):\n"
        "    current_pythonpath = os.environ.get('PYTHONPATH', '')\n"
        "    os.environ['PYTHONPATH'] = repo_src_dir + (os.pathsep + current_pythonpath if current_pythonpath else '')\n"
        "try:\n"
        "    import modelshub.runner.run_experiment  # noqa: F401\n"
        "except ImportError:\n"
        "    hub_pkg = os.environ.get('MODELSHUB_PACKAGE_SPEC', 'git+https://github.com/Wip-Sama/ModelsHub.git')\n"
        "    print(f'Installing modelshub runner ({hub_pkg})...', flush=True)\n"
        "    subprocess.check_call([sys.executable, '-m', 'pip', 'install', '-q', hub_pkg])\n"
        "cloud_requirements = os.path.join(repo_dir, 'requirements-cloud.txt')\n"
        "if os.path.isfile(cloud_requirements):\n"
        "    print(f'Installing project cloud requirements from {cloud_requirements}...', flush=True)\n"
        "    subprocess.check_call([sys.executable, '-m', 'pip', 'install', '-q', '-r', cloud_requirements])\n"
    )


def build_runner_argv_snippet(cfg_var: str) -> str:
    """Return a Python snippet constructing ``cmd`` for ``python -m modelshub.runner.run_experiment``."""
    return (
        "cmd = [\n"
        "    sys.executable, '-m', 'modelshub.runner.run_experiment',\n"
        f"    '--job-id', {cfg_var}['job_id'],\n"
        f"    '--runner-mode', {cfg_var}['runner_mode'],\n"
        f"    '--entrypoint', {cfg_var}['entrypoint'],\n"
        f"    '--config', {cfg_var}['config_path'],\n"
        f"    '--max-runtime-minutes', str({cfg_var}['max_runtime_minutes']),\n"
        "]\n"
        f"if {cfg_var}.get('dataset_spec'):\n"
        f"    cmd.extend(['--dataset', {cfg_var}['dataset_spec']])\n"
        f"if {cfg_var}.get('batches'):\n"
        f"    cmd.extend(['--batches', ','.join({cfg_var}['batches'])])\n"
        f"if {cfg_var}.get('feature_pack_spec'):\n"
        f"    cmd.extend(['--feature-pack', {cfg_var}['feature_pack_spec']])\n"
        f"if {cfg_var}.get('split_spec'):\n"
        f"    cmd.extend(['--split', {cfg_var}['split_spec']])\n"
        f"if {cfg_var}.get('split_hash'):\n"
        f"    cmd.extend(['--split-hash', {cfg_var}['split_hash']])\n"
        f"if {cfg_var}.get('resume_checkpoint_remote'):\n"
        f"    cmd.extend(['--resume-checkpoint-remote', {cfg_var}['resume_checkpoint_remote']])\n"
        f"if {cfg_var}.get('resume_run_id'):\n"
        f"    cmd.extend(['--resume-run-id', {cfg_var}['resume_run_id']])\n"
        f"for ov in {cfg_var}.get('overrides', []):\n"
        "    cmd.extend(['--override', ov])\n"
    )


class KaggleDispatcher:
    """Runs Kaggle CLI operations using strictly isolated per-user credentials and config dirs."""

    def __init__(
        self,
        data_dir: Path,
        slots_per_user: int = 2,
        slug_prefix: str = "modelshub-train",
        command_runner: CommandRunner | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.slots_per_user = max(1, min(2, int(slots_per_user)))
        self.slug_prefix = slug_prefix.strip().strip("/") or "modelshub-train"
        self._run_cmd = command_runner or self._default_run_cmd

    @staticmethod
    def _default_run_cmd(
        cmd: list[str],
        *,
        env: dict[str, str],
        log_file: Path | None = None,
        timeout: float = 180.0,
    ) -> subprocess.CompletedProcess[str]:
        if log_file is not None:
            with open(log_file, "a", encoding="utf-8") as lf:
                lf.write(f"\n$ {' '.join(cmd)}\n")
                lf.flush()
                return subprocess.run(
                    cmd,
                    env=env,
                    stdout=lf,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
        return subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def user_config_dir(self, user_id: str) -> Path:
        cfg_dir = self.data_dir / "users" / user_id / "kaggle"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        return cfg_dir

    def build_env(self, user_id: str, creds: dict[str, Any]) -> dict[str, str]:
        """Build an isolated subprocess environment containing only this user's Kaggle credentials."""
        env = os.environ.copy()
        for key in ("KAGGLE_API_TOKEN", "KAGGLE_KEY", "KAGGLE_USERNAME", "KAGGLE_CONFIG_DIR"):
            env.pop(key, None)

        cfg_dir = self.user_config_dir(user_id)
        env["KAGGLE_CONFIG_DIR"] = str(cfg_dir)

        username = str(creds.get("username") or "").strip()
        secret = str(creds.get("secret") or "").strip()
        legacy_key = str(creds.get("legacy_key") or "").strip()
        if username:
            env["KAGGLE_USERNAME"] = username
        if secret:
            env["KAGGLE_API_TOKEN"] = secret
        elif legacy_key:
            env["KAGGLE_KEY"] = legacy_key
        return env

    def slot_slug(self, username: str, slot_index: int) -> str:
        return f"{username}/{self.slug_prefix}-slot{slot_index}"

    def choose_slot(
        self, username: str, busy_slots: set[str], explicit_slot: str | None = None
    ) -> str:
        if explicit_slot:
            return explicit_slot
        for idx in range(1, self.slots_per_user + 1):
            candidate = self.slot_slug(username, idx)
            if candidate not in busy_slots:
                return candidate
        return self.slot_slug(username, 1)

    def render_kernel_bundle(
        self,
        *,
        work_dir: Path,
        job: dict[str, Any],
        slug: str,
        repo_url: str,
        hub_public_url: str,
        bootstrap_ticket: str,
    ) -> Path:
        work_dir.mkdir(parents=True, exist_ok=True)
        title = slug.split("/")[-1].replace("-", " ").title()
        ds_sources = json.loads(job.get("kaggle_dataset_sources_json") or "[]")
        metadata = {
            "id": slug,
            "title": title,
            "code_file": "train_kaggle.py",
            "language": "python",
            "kernel_type": "script",
            "is_private": True,
            "enable_gpu": True,
            "enable_tpu": False,
            "enable_internet": True,
            "dataset_sources": list(ds_sources),
            "competition_sources": [],
            "kernel_sources": [],
            "model_sources": [],
        }
        (work_dir / "kernel-metadata.json").write_text(
            json.dumps(metadata, indent=2), encoding="utf-8"
        )

        job_cfg = {
            "job_id": job["id"],
            "repo_url": repo_url,
            "branch": job.get("git_branch") or "main",
            "runner_mode": job.get("runner_mode") or "contract",
            "entrypoint": job.get("entrypoint") or "train",
            "config_path": job["config_path"],
            "dataset_spec": job.get("dataset_spec") or "",
            "batches": json.loads(job.get("batches_json") or "[]"),
            "feature_pack_spec": job.get("feature_pack_spec") or "",
            "split_spec": job.get("split_spec") or "",
            "split_hash": job.get("split_hash") or "",
            "resume_checkpoint_remote": job.get("resume_checkpoint_remote") or "",
            "resume_run_id": job.get("resume_run_id") or "",
            "max_runtime_minutes": int(job.get("max_runtime_minutes") or 660),
            "overrides": json.loads(job.get("overrides_json") or "[]"),
            "kaggle_dataset_sources": list(ds_sources),
            "hub_public_url": hub_public_url.rstrip("/"),
            "bootstrap_ticket": bootstrap_ticket,
        }
        script = (
            "import json, os, subprocess, sys, urllib.request\n"
            f"JOB = json.loads({json.dumps(job_cfg)!r})\n"
            "req = urllib.request.Request(\n"
            "    JOB['hub_public_url'] + '/api/jobs/redeem-bootstrap',\n"
            "    data=json.dumps({'ticket': JOB['bootstrap_ticket']}).encode('utf-8'),\n"
            "    headers={'Content-Type': 'application/json'},\n"
            "    method='POST',\n"
            ")\n"
            "with urllib.request.urlopen(req, timeout=30) as resp:\n"
            "    boot = json.loads(resp.read().decode('utf-8'))\n"
            "for k, v in boot.get('env', {}).items():\n"
            "    if v:\n"
            "        os.environ[k] = str(v)\n"
            + build_repo_checkout_snippet("/kaggle/working/project_repo", "JOB")
            + build_runner_argv_snippet("JOB")
            + "for _slug in JOB.get('kaggle_dataset_sources', []):\n"
            "    _slug_s = str(_slug).strip().strip('/')\n"
            "    _leaf = _slug_s.split('/')[-1] if _slug_s else ''\n"
            "    if _leaf:\n"
            "        _candidates = [\n"
            "            '/kaggle/input/' + _leaf,\n"
            "            '/kaggle/input/datasets/' + _slug_s,\n"
            "            '/kaggle/input/' + _slug_s,\n"
            "        ]\n"
            "        _resolved = next((p for p in _candidates if os.path.isdir(p)), _candidates[0])\n"
            "        cmd.extend(['--local-dataset-dir', _resolved])\n"
            "subprocess.check_call(cmd, cwd=repo_dir)\n"
        )
        (work_dir / "train_kaggle.py").write_text(script, encoding="utf-8")
        return work_dir

    def push_kernel(
        self,
        *,
        user_id: str,
        creds: dict[str, Any],
        job: dict[str, Any],
        slug: str,
        repo_url: str,
        hub_public_url: str,
        bootstrap_ticket: str,
        log_file: Path,
    ) -> None:
        bundle_dir = self.data_dir / "jobs" / f"{job['id']}_kaggle"
        self.render_kernel_bundle(
            work_dir=bundle_dir,
            job=job,
            slug=slug,
            repo_url=repo_url,
            hub_public_url=hub_public_url,
            bootstrap_ticket=bootstrap_ticket,
        )
        env = self.build_env(user_id, creds)
        try:
            proc = self._run_cmd(
                ["kaggle", "kernels", "push", "-p", str(bundle_dir)],
                env=env,
                log_file=log_file,
                timeout=180.0,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"kaggle kernels push failed (exit {proc.returncode})")
        finally:
            shutil.rmtree(bundle_dir, ignore_errors=True)

    def test_credentials(self, user_id: str, creds: dict[str, Any]) -> dict[str, Any]:
        env = self.build_env(user_id, creds)
        proc = self._run_cmd(
            ["kaggle", "kernels", "list", "--mine", "--page-size", "1"],
            env=env,
            timeout=30.0,
        )
        ok = proc.returncode == 0
        msg = (proc.stdout or proc.stderr or "").strip()[:300]
        return {"ok": ok, "message": msg or ("Kaggle credentials valid." if ok else "Kaggle auth failed.")}

    def kernel_status(self, user_id: str, creds: dict[str, Any], slug: str) -> dict[str, Any]:
        env = self.build_env(user_id, creds)
        proc = self._run_cmd(["kaggle", "kernels", "status", slug], env=env, timeout=30.0)
        return {
            "slug": slug,
            "url": f"https://www.kaggle.com/code/{slug}",
            "returncode": proc.returncode,
            "status_text": (proc.stdout or proc.stderr or "").strip(),
        }

    def kernel_logs(
        self,
        user_id: str,
        creds: dict[str, Any],
        slug: str,
        tail_chars: int = 8000,
    ) -> dict[str, Any]:
        env = self.build_env(user_id, creds)
        tmp_dir = self.data_dir / "jobs" / f"_klog_{user_id}"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            proc = self._run_cmd(
                ["kaggle", "kernels", "output", slug, "-p", str(tmp_dir)],
                env=env,
                timeout=60.0,
            )
            log_files = sorted(tmp_dir.glob("*.log"))
            log_text = ""
            if log_files:
                raw = log_files[0].read_text(encoding="utf-8", errors="replace")
                log_text = raw[-max(500, int(tail_chars)) :]
            return {
                "slug": slug,
                "returncode": proc.returncode,
                "message": (proc.stdout or proc.stderr or "").strip(),
                "logs": log_text,
            }
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
