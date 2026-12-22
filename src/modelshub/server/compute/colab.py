"""Per-user isolated Google Colab dispatcher via ``google-colab-cli``."""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modelshub.server.compute.kaggle import (
    build_repo_checkout_snippet,
    build_runner_argv_snippet,
)

logger = logging.getLogger(__name__)

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


class ColabDispatcher:
    """Runs Colab jobs with per-user isolated ``CLOUDSDK_CONFIG`` and ``HOME`` directories."""

    def __init__(
        self,
        data_dir: Path,
        auth_flag: str = "adc",
        command_runner: CommandRunner | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.auth_flag = auth_flag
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

    def _user_dirs(self, user_id: str) -> tuple[Path, Path]:
        gcloud_dir = self.data_dir / "users" / user_id / "gcloud"
        home_dir = self.data_dir / "users" / user_id / "home"
        gcloud_dir.mkdir(parents=True, exist_ok=True)
        home_dir.mkdir(parents=True, exist_ok=True)
        return gcloud_dir, home_dir

    def materialize_adc(self, user_id: str, creds: dict[str, Any]) -> Path:
        """Write the user's decrypted Google ADC JSON with ``0600`` permissions."""
        gcloud_dir, _ = self._user_dirs(user_id)
        adc_path = gcloud_dir / "application_default_credentials.json"
        adc_obj = creds.get("adc_json")
        if adc_obj is None and creds.get("secret"):
            adc_obj = json.loads(str(creds["secret"]))
        if not isinstance(adc_obj, dict):
            raise ValueError("Colab ADC credential must be a valid JSON object.")
        tmp = adc_path.with_suffix(".json.part")
        tmp.write_text(json.dumps(adc_obj, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, adc_path)
        return adc_path

    def build_env(self, user_id: str, creds: dict[str, Any]) -> dict[str, str]:
        gcloud_dir, home_dir = self._user_dirs(user_id)
        adc_path = self.materialize_adc(user_id, creds)
        env = os.environ.copy()
        env["CLOUDSDK_CONFIG"] = str(gcloud_dir)
        env["GOOGLE_APPLICATION_CREDENTIALS"] = str(adc_path)
        env["HOME"] = str(home_dir)
        return env

    def build_bootstrap_script(
        self,
        *,
        job: dict[str, Any],
        repo_url: str,
        hub_public_url: str,
        bootstrap_ticket: str,
    ) -> str:
        cfg = {
            "job_id": job["id"],
            "repo_url": repo_url,
            "branch": job.get("git_branch") or "main",
            "runner_mode": job.get("runner_mode") or "contract",
            "entrypoint": job.get("entrypoint") or "train",
            "config_path": job["config_path"],
            "dataset_spec": job.get("dataset_spec") or "",
            "batches": json.loads(job.get("batches_json") or "[]"),
            "gdrive_cache_dir": job.get("gdrive_cache_dir") or "",
            "feature_pack_spec": job.get("feature_pack_spec") or "",
            "split_spec": job.get("split_spec") or "",
            "split_hash": job.get("split_hash") or "",
            "resume_checkpoint_remote": job.get("resume_checkpoint_remote") or "",
            "resume_run_id": job.get("resume_run_id") or "",
            "max_runtime_minutes": int(job.get("max_runtime_minutes") or 660),
            "overrides": json.loads(job.get("overrides_json") or "[]"),
            "hub_public_url": hub_public_url.rstrip("/"),
            "bootstrap_ticket": bootstrap_ticket,
        }
        return (
            "import json, os, subprocess, sys, urllib.request\n"
            f"JOB = json.loads({json.dumps(cfg)!r})\n"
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
            + build_repo_checkout_snippet("/content/project_repo", "JOB")
            + build_runner_argv_snippet("JOB")
            + "if JOB.get('gdrive_cache_dir'):\n"
            "    if not os.path.isdir('/content/drive/MyDrive'):\n"
            "        try:\n"
            "            from google.colab import drive\n"
            "            drive.mount('/content/drive')\n"
            "        except Exception as _drv_exc:\n"
            "            print(f'Warning: Could not auto-mount Google Drive: {_drv_exc}', flush=True)\n"
            "    ds_name = (JOB.get('dataset_spec') or 'default').split('@', 1)[0].strip()\n"
            "    ds_cache = os.path.join(JOB['gdrive_cache_dir'], ds_name)\n"
            "    cmd.extend(['--local-dataset-dir', ds_cache, '--write-local-cache-dir', ds_cache])\n"
            "proc = subprocess.Popen(cmd, cwd=repo_dir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)\n"
            "assert proc.stdout is not None\n"
            "for line in proc.stdout:\n"
            "    print(line, end='', flush=True)\n"
            "rc = proc.wait()\n"
            "if rc != 0:\n"
            "    raise subprocess.CalledProcessError(rc, cmd)\n"
        )

    def run_job(
        self,
        *,
        user_id: str,
        creds: dict[str, Any],
        job: dict[str, Any],
        repo_url: str,
        hub_public_url: str,
        bootstrap_ticket: str,
        log_file: Path,
    ) -> None:
        """Launch a Colab VM, run the experiment, and guarantee VM teardown in ``finally``."""
        session_name = job["id"]
        env = self.build_env(user_id, creds)
        script = self.build_bootstrap_script(
            job=job,
            repo_url=repo_url,
            hub_public_url=hub_public_url,
            bootstrap_ticket=bootstrap_ticket,
        )
        script_path = self.data_dir / "jobs" / f"{session_name}_bootstrap.py"
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(script, encoding="utf-8")

        try:
            res_new = self._run_cmd(
                ["colab", "--auth", self.auth_flag, "new", "-s", session_name, "--gpu", job["gpu"]],
                env=env,
                log_file=log_file,
                timeout=300.0,
            )
            if res_new.returncode != 0:
                raise RuntimeError(f"colab new failed (exit {res_new.returncode})")

            res_exec = self._run_cmd(
                [
                    "colab",
                    "--auth",
                    self.auth_flag,
                    "exec",
                    "-s",
                    session_name,
                    "--timeout",
                    "0",
                    "-f",
                    str(script_path),
                ],
                env=env,
                log_file=log_file,
                timeout=(int(job.get("max_runtime_minutes") or 660) + 30) * 60.0,
            )
            if res_exec.returncode != 0:
                raise RuntimeError(f"colab exec failed (exit {res_exec.returncode})")
        finally:
            try:
                self._run_cmd(
                    ["colab", "--auth", self.auth_flag, "stop", "-s", session_name],
                    env=env,
                    log_file=log_file,
                    timeout=60.0,
                )
            except Exception as exc:
                logger.warning("Colab teardown warning for %s: %s", session_name, exc)
            script_path.unlink(missing_ok=True)

    def usage(self, user_id: str, creds: dict[str, Any]) -> dict[str, Any]:
        env = self.build_env(user_id, creds)
        proc = self._run_cmd(["colab", "--auth", self.auth_flag, "usage"], env=env, timeout=30.0)
        return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}

    def stop_session(self, user_id: str, creds: dict[str, Any], session_name: str) -> dict[str, Any]:
        env = self.build_env(user_id, creds)
        proc = self._run_cmd(
            ["colab", "--auth", self.auth_flag, "stop", "-s", session_name],
            env=env,
            timeout=60.0,
        )
        return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}

    def stop_all(self, user_id: str, creds: dict[str, Any]) -> dict[str, Any]:
        env = self.build_env(user_id, creds)
        proc = self._run_cmd(
            ["colab", "--auth", self.auth_flag, "stop", "--all"],
            env=env,
            timeout=60.0,
        )
        return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}

    def test_credentials(self, user_id: str, creds: dict[str, Any]) -> dict[str, Any]:
        res = self.usage(user_id, creds)
        ok = res["returncode"] == 0
        msg = (res["stdout"] or res["stderr"] or "").strip()[:300]
        return {
            "ok": ok,
            "message": msg or ("Colab ADC valid." if ok else "Colab ADC verification failed."),
        }
