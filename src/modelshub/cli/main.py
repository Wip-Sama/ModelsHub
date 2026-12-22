"""Unified CLI (``modelshub``) for auth, credentials, datasets, packs, models, jobs & diagnostics."""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import time
import webbrowser
from pathlib import Path
from typing import Any

import httpx
import typer
from rich.console import Console
from rich.table import Table

from modelshub.cli.client import HubClient, load_cli_config, save_cli_config
from modelshub.datasets.registry import DatasetRegistry
from modelshub.mlflow.auth import (
    configure_mlflow_auth,
    load_dotenv_file,
    run_mlflow_smoke_test,
    verify_mlflow_connection,
)
from modelshub.mlflow.model_puller import list_remote_models, pull_remote_model
from modelshub.storage.backends import (
    FTPStorageBackend,
    HubHTTPSBackend,
    StorageBackend,
    normalize_posix_path,
    sha256_file,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("modelshub.cli")
console = Console()

app = typer.Typer(
    name="modelshub",
    help="ModelsHub CLI: Auth, Encrypted Creds, Datasets/Packs, Models, Cloud Jobs & Diagnostics.",
    no_args_is_help=True,
)
auth_app = typer.Typer(help="Authenticate with OIDC Device Flow or manage PATs.", no_args_is_help=True)
creds_app = typer.Typer(help="Manage your encrypted Kaggle, Colab, MLflow & GitHub credentials.", no_args_is_help=True)
dataset_app = typer.Typer(help="Manage versioned, layered-batch datasets on storage.", no_args_is_help=True)
pack_app = typer.Typer(help="Publish, list, and pull immutable Feature Packs & splits.", no_args_is_help=True)
model_app = typer.Typer(help="List and pull remotely trained models from MLflow or storage.", no_args_is_help=True)
colab_app = typer.Typer(help="Inspect Colab Compute Units and stop active sessions.", no_args_is_help=True)
cache_app = typer.Typer(help="Inspect or clear the Hub SSD archive cache.", no_args_is_help=True)
notify_app = typer.Typer(help="Configure and test Telegram Bot notifications.", no_args_is_help=True)

app.add_typer(auth_app, name="auth")
app.add_typer(creds_app, name="creds")
app.add_typer(dataset_app, name="dataset")
app.add_typer(pack_app, name="pack")
app.add_typer(model_app, name="model")
app.add_typer(colab_app, name="colab")
app.add_typer(cache_app, name="cache")
app.add_typer(notify_app, name="notify")


def _client() -> HubClient:
    return HubClient()


def _handle_error(exc: Exception) -> None:
    console.print(f"[bold red]Error:[/bold red] {exc}")
    raise typer.Exit(code=1) from exc


def _detect_git_branch() -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        branch = proc.stdout.strip()
        if proc.returncode == 0 and branch and branch != "HEAD":
            return branch
    except (OSError, subprocess.SubprocessError):
        pass
    return "main"


def _default_adc_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        win_path = Path(appdata) / "gcloud" / "application_default_credentials.json"
        if win_path.is_file():
            return win_path
    return Path.home() / ".config" / "gcloud" / "application_default_credentials.json"


def _resolve_storage(via_hub: bool) -> StorageBackend:
    load_dotenv_file()
    if not via_hub and (os.environ.get("FTP_HOST") or os.environ.get("ARUBA_FTP_HOST")):
        return FTPStorageBackend.from_env()
    hub_url, token = load_cli_config()
    public_base = (
        os.environ.get("STORAGE_PUBLIC_BASE_URL")
        or os.environ.get("ARUBA_PUBLIC_BASE_URL")
        or ""
    ).strip()
    return HubHTTPSBackend(hub_url=hub_url, api_token=token, public_base_url=public_base)


# ---------------------------------------------------------------------------
# Auth commands
# ---------------------------------------------------------------------------
@auth_app.command("login")
def auth_login(
    hub_url: str = typer.Option(..., "--hub-url", prompt="ModelsHub URL", help="e.g. https://hub.example.com"),
    token: str | None = typer.Option(None, "--token", help="Save an existing PAT directly"),
    token_name: str = typer.Option("cli-login", "--token-name", help="Name for the minted CLI PAT"),
    device: bool = typer.Option(
        False,
        "--device",
        help="Use direct OIDC RFC 8628 Device Flow instead of Hub Browser Handoff",
    ),
    no_browser: bool = typer.Option(False, "--no-browser", help="Print login URL without auto-opening browser"),
) -> None:
    """Authenticate via Hub Browser Handoff (default), OIDC Device Flow (--device), or PAT (--token)."""
    clean_url = hub_url.strip().rstrip("/")
    if token:
        path = save_cli_config(clean_url, token)
        console.print(f"[bold green]Saved Hub credentials[/bold green] to {path}")
        return

    client = HubClient(hub_url=clean_url, token="")
    try:
        if not device:
            start = client.request(
                "POST",
                "/api/auth/cli/start",
                json_body={"token_name": token_name, "client_host": platform.node()},
            )
            url = str(start.get("verification_uri") or "")
            console.print(f"[bold cyan]Open:[/bold cyan] {url}")
            if start.get("user_code"):
                console.print(f"[bold yellow]Code:[/bold yellow] {start['user_code']}")
            if url and not no_browser:
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
            interval = max(2, int(start.get("interval", 2)))
            deadline = time.monotonic() + int(start.get("expires_in", 600))
            while time.monotonic() < deadline:
                time.sleep(interval)
                res = client.request(
                    "POST",
                    "/api/auth/cli/poll",
                    json_body={
                        "request_id": start["request_id"],
                        "poll_secret": start["poll_secret"],
                    },
                )
                if res.get("status") == "approved":
                    path = save_cli_config(clean_url, res["token"])
                    user = res.get("user", {})
                    console.print(
                        f"[bold green]Logged in as {user.get('display_name')} ({user.get('email')})![/bold green] "
                        f"Saved PAT {res.get('token_prefix')} to {path}"
                    )
                    return
                if res.get("status") == "error":
                    raise RuntimeError(f"CLI login failed: {res.get('detail')}")
            raise RuntimeError("CLI login timed out.")

        start = client.request("POST", "/api/auth/device/start")
        url = str(start.get("verification_uri_complete") or start.get("verification_uri") or "")
        console.print(f"[bold cyan]Open:[/bold cyan] {url}")
        if start.get("user_code"):
            console.print(f"[bold yellow]Code:[/bold yellow] {start['user_code']}")
        if url and not no_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        interval = max(2, int(start.get("interval", 5)))
        deadline = time.monotonic() + int(start.get("expires_in", 300))
        while time.monotonic() < deadline:
            time.sleep(interval)
            res = client.request(
                "POST",
                "/api/auth/device/poll",
                json_body={"device_code": start["device_code"], "token_name": token_name},
            )
            if res.get("status") == "approved":
                path = save_cli_config(clean_url, res["token"])
                user = res.get("user", {})
                console.print(
                    f"[bold green]Logged in as {user.get('display_name')} ({user.get('email')})![/bold green] "
                    f"Saved PAT {res.get('token_prefix')} to {path}"
                )
                return
            if res.get("status") == "slow_down":
                interval += 2
            elif res.get("status") == "error":
                raise RuntimeError(f"Device login failed: {res.get('detail')}")
        raise RuntimeError("Device login timed out.")
    except Exception as exc:
        _handle_error(exc)


@auth_app.command("whoami")
def auth_whoami() -> None:
    """Show the currently authenticated Hub user and scopes."""
    try:
        console.print_json(json.dumps(_client().request("GET", "/api/me")))
    except Exception as exc:
        _handle_error(exc)


@auth_app.command("tokens")
def auth_tokens() -> None:
    """List your Personal Access Tokens."""
    try:
        tokens = _client().request("GET", "/api/tokens")
        table = Table(title="Personal Access Tokens")
        table.add_column("ID", style="cyan")
        table.add_column("Name")
        table.add_column("Prefix", style="green")
        table.add_column("Scopes")
        table.add_column("Status")
        for t in tokens:
            st = "revoked" if t.get("revoked_at") else "active"
            table.add_row(t["id"], t["name"], t["token_prefix"], ", ".join(t.get("scopes", [])), st)
        console.print(table)
    except Exception as exc:
        _handle_error(exc)


@auth_app.command("token-create")
def auth_token_create(
    name: str = typer.Option(..., "--name", help="Descriptive token name"),
    expires_days: int = typer.Option(90, "--expires-days", help="Expiry in days"),
) -> None:
    """Mint a new Personal Access Token."""
    try:
        res = _client().request(
            "POST",
            "/api/tokens",
            json_body={"name": name, "expires_days": expires_days},
        )
        console.print(f"[bold green]Created token {res['token_prefix']}:[/bold green] {res['token']}")
        console.print("[yellow]Save this token now — it will not be shown again.[/yellow]")
    except Exception as exc:
        _handle_error(exc)


# ---------------------------------------------------------------------------
# Per-user encrypted credentials commands
# ---------------------------------------------------------------------------
@creds_app.command("list")
def creds_list() -> None:
    """Show status of your personal encrypted credentials."""
    try:
        rows = _client().request("GET", "/api/credentials")
        table = Table(title="My Encrypted Credentials")
        table.add_column("Provider", style="cyan")
        table.add_column("Configured")
        table.add_column("Username")
        table.add_column("Hint")
        table.add_column("Verification")
        for r in rows:
            table.add_row(
                r["provider"],
                "yes" if r["configured"] else "no",
                r.get("username") or "-",
                r.get("masked_hint") or "-",
                r.get("verification_status") or "-",
            )
        console.print(table)
    except Exception as exc:
        _handle_error(exc)


@creds_app.command("set-kaggle")
def creds_set_kaggle(
    username: str = typer.Option(..., "--username", prompt="Kaggle username"),
    token: str = typer.Option(..., "--token", prompt="Kaggle API Token (KGAT_...)", hide_input=True),
) -> None:
    """Store your personal Kaggle credentials encrypted on the Hub."""
    try:
        res = _client().request(
            "PUT",
            "/api/credentials/kaggle",
            json_body={"username": username, "secret": token},
        )
        console.print(f"[bold green]Saved Kaggle credentials[/bold green] ({res['username']}, {res['masked_hint']})")
    except Exception as exc:
        _handle_error(exc)


@creds_app.command("link-colab")
def creds_link_colab(
    adc_file: Path | None = typer.Option(None, "--adc-file", help="Path to application_default_credentials.json"),
) -> None:
    """Upload your personal Google ADC JSON encrypted to the Hub for Colab execution."""
    path = adc_file or _default_adc_path()
    try:
        if not path.is_file():
            raise FileNotFoundError(
                f"ADC file not found at {path}. Run:\n"
                "  gcloud auth application-default login "
                "--scopes=openid,https://www.googleapis.com/auth/cloud-platform,"
                "https://www.googleapis.com/auth/userinfo.email,"
                "https://www.googleapis.com/auth/colaboratory"
            )
        adc_obj = json.loads(path.read_text(encoding="utf-8"))
        res = _client().request(
            "PUT",
            "/api/credentials/colab",
            json_body={"username": "adc", "adc_json": adc_obj},
        )
        console.print(f"[bold green]Linked Google Colab ADC[/bold green] ({res['masked_hint']})")
    except Exception as exc:
        _handle_error(exc)


@creds_app.command("set-mlflow")
def creds_set_mlflow(
    username: str = typer.Option(..., "--username", prompt="MLflow OIDC username/email"),
    access_key: str = typer.Option(..., "--access-key", prompt="MLflow Access Key", hide_input=True),
) -> None:
    """Store your personal MLflow OIDC credentials encrypted on the Hub."""
    try:
        res = _client().request(
            "PUT",
            "/api/credentials/mlflow",
            json_body={"username": username, "secret": access_key},
        )
        console.print(f"[bold green]Saved MLflow credentials[/bold green] ({res['username']}, {res['masked_hint']})")
    except Exception as exc:
        _handle_error(exc)


@creds_app.command("set-github")
def creds_set_github(
    token: str = typer.Option(..., "--token", prompt="GitHub Fine-Grained Read-Only PAT", hide_input=True),
) -> None:
    """Store an optional personal GitHub PAT override encrypted on the Hub."""
    try:
        res = _client().request(
            "PUT",
            "/api/credentials/github",
            json_body={"username": "github", "secret": token},
        )
        console.print(f"[bold green]Saved GitHub PAT[/bold green] ({res['masked_hint']})")
    except Exception as exc:
        _handle_error(exc)


@creds_app.command("test")
def creds_test(
    provider: str = typer.Argument(..., help="kaggle | colab | mlflow | github"),
) -> None:
    """Test your stored credential for a provider."""
    try:
        res = _client().request("POST", f"/api/credentials/{provider}/test")
        color = "green" if res.get("ok") else "red"
        console.print(f"[bold {color}]{provider}:[/bold {color}] {res.get('message')}")
    except Exception as exc:
        _handle_error(exc)


# ---------------------------------------------------------------------------
# Layered-batch Dataset commands
# ---------------------------------------------------------------------------
@dataset_app.command("init")
def dataset_init(
    name: str = typer.Argument(..., help="Dataset name (e.g. webtoon-unified)"),
    local_dir: str = typer.Argument(..., help="Local dataset folder to upload as v1"),
    batch_name: str = typer.Option("batch000_base", "--batch-name"),
    note: str = typer.Option("", "--note"),
    via_hub: bool = typer.Option(True, "--via-hub/--direct-ftp"),
) -> None:
    """Initialize a new versioned layered-batch dataset (v1)."""
    try:
        registry = DatasetRegistry(_resolve_storage(via_hub))
        manifest = registry.init_dataset(name, local_dir, batch_name=batch_name, note=note)
        console.print(f"[bold green]Initialized {name}@{manifest['latest']}[/bold green] (batch: {batch_name})")
    except Exception as exc:
        _handle_error(exc)


@dataset_app.command("add-batch")
def dataset_add_batch(
    name: str = typer.Argument(...),
    local_dir: str = typer.Argument(...),
    batch_name: str = typer.Option(..., "--batch-name"),
    note: str = typer.Option("", "--note"),
    base_version: str = typer.Option("latest", "--base-version"),
    via_hub: bool = typer.Option(True, "--via-hub/--direct-ftp"),
) -> None:
    """Upload ONLY a new incremental batch and layer it onto an existing dataset version."""
    try:
        registry = DatasetRegistry(_resolve_storage(via_hub))
        manifest = registry.add_batch(name, local_dir, batch_name=batch_name, note=note, base_version=base_version)
        latest = manifest["latest"]
        console.print(
            f"[bold green]Published {name}@{latest}[/bold green] -> batches: {manifest['versions'][latest]['batches']}"
        )
    except Exception as exc:
        _handle_error(exc)


@dataset_app.command("replace-batch")
def dataset_replace_batch(
    name: str = typer.Argument(...),
    old_batch: str = typer.Argument(...),
    local_dir: str = typer.Argument(...),
    new_batch_name: str | None = typer.Option(None, "--new-batch-name"),
    base_version: str = typer.Option("latest", "--base-version"),
    note: str = typer.Option("", "--note"),
    via_hub: bool = typer.Option(True, "--via-hub/--direct-ftp"),
) -> None:
    """Replace a single batch in a new version while keeping older versions reproducible."""
    try:
        registry = DatasetRegistry(_resolve_storage(via_hub))
        manifest = registry.replace_batch(
            name, old_batch, local_dir, new_batch_name=new_batch_name, note=note, base_version=base_version
        )
        latest = manifest["latest"]
        console.print(
            f"[bold green]Published {name}@{latest}[/bold green] -> batches: {manifest['versions'][latest]['batches']}"
        )
    except Exception as exc:
        _handle_error(exc)


@dataset_app.command("publish")
def dataset_publish(
    name: str = typer.Argument(...),
    local_dir: str = typer.Argument(...),
    batch_name: str | None = typer.Option(None, "--batch-name"),
    note: str = typer.Option("", "--note"),
    via_hub: bool = typer.Option(True, "--via-hub/--direct-ftp"),
) -> None:
    """Publish a full replacement dataset version."""
    try:
        registry = DatasetRegistry(_resolve_storage(via_hub))
        manifest = registry.publish_replacement(name, local_dir, batch_name=batch_name, note=note)
        console.print(f"[bold green]Published full replacement {name}@{manifest['latest']}[/bold green]")
    except Exception as exc:
        _handle_error(exc)


@dataset_app.command("versions")
def dataset_versions(
    name: str = typer.Argument(...),
    via_hub: bool = typer.Option(True, "--via-hub/--direct-ftp"),
) -> None:
    """List all versions and layered batches for a dataset."""
    try:
        registry = DatasetRegistry(_resolve_storage(via_hub))
        manifest = registry.load_manifest(name)
        table = Table(title=f"Dataset '{name}' (latest: {manifest.get('latest')})")
        table.add_column("Version", style="cyan")
        table.add_column("Batches", style="green")
        table.add_column("Created (UTC)")
        table.add_column("Note")
        for ver, info in manifest.get("versions", {}).items():
            table.add_row(ver, ", ".join(info.get("batches", [])), str(info.get("created_utc", "")), str(info.get("note", "")))
        console.print(table)
    except Exception as exc:
        _handle_error(exc)


@dataset_app.command("info")
def dataset_info(
    name: str = typer.Argument(...),
    via_hub: bool = typer.Option(True, "--via-hub/--direct-ftp"),
) -> None:
    """Show batch archive sizes and SHA-256 digests from the dataset manifest."""
    try:
        registry = DatasetRegistry(_resolve_storage(via_hub))
        manifest = registry.load_manifest(name)
        table = Table(title=f"Dataset '{name}' Batches (latest: {manifest.get('latest')})")
        table.add_column("Batch", style="cyan")
        table.add_column("Size (MB)", justify="right", style="green")
        table.add_column("SHA-256 (prefix)")
        table.add_column("Remote Key")
        for b_name, meta in manifest.get("batches", {}).items():
            size_mb = round(float(meta.get("size_bytes", 0)) / (1024 * 1024), 2)
            table.add_row(b_name, f"{size_mb:.2f}", str(meta.get("sha256", ""))[:16], str(meta.get("remote_key", "")))
        console.print(table)
    except Exception as exc:
        _handle_error(exc)


@dataset_app.command("publish-kaggle")
def dataset_publish_kaggle(
    dataset_spec: str = typer.Argument(..., help="Dataset spec, e.g. 'my-ds@latest'"),
    slug: str = typer.Option(..., "--slug", help="Target Kaggle dataset slug '<user>/<name>'"),
    title: str | None = typer.Option(None, "--title"),
    public: bool = typer.Option(False, "--public"),
    via_hub: bool = typer.Option(True, "--via-hub/--direct-ftp"),
) -> None:
    """Publish a versioned dataset as a native Kaggle Dataset for instant /kaggle/input mounts."""
    clean_slug = slug.strip().strip("/")
    if "/" not in clean_slug:
        console.print("[bold red]--slug must be in '<username>/<dataset-name>' format.[/bold red]")
        raise typer.Exit(code=1)
    kaggle_bin = shutil.which("kaggle")
    if not kaggle_bin:
        console.print("[bold red]Kaggle CLI ('kaggle') not found in PATH.[/bold red]")
        raise typer.Exit(code=1)
    try:
        registry = DatasetRegistry(_resolve_storage(via_hub))
        with tempfile.TemporaryDirectory(prefix="modelshub_kaggle_ds_") as tmp_dir:
            raw_root_str, _, meta = registry.materialize_dataset(dataset_spec=dataset_spec, dest_dir=Path(tmp_dir))
            upload_dir = Path(raw_root_str)
            ds_title = title or clean_slug.split("/")[-1].replace("-", " ").title()
            (upload_dir / "dataset-metadata.json").write_text(
                json.dumps({"title": ds_title, "id": clean_slug, "licenses": [{"name": "unknown"}]}, indent=2),
                encoding="utf-8",
            )
            status_proc = subprocess.run([kaggle_bin, "datasets", "status", clean_slug], capture_output=True, text=True, check=False)
            if status_proc.returncode == 0:
                cmd = [kaggle_bin, "datasets", "version", "-p", str(upload_dir), "-m", f"Sync {dataset_spec}", "--dir-mode", "zip"]
            else:
                cmd = [kaggle_bin, "datasets", "create", "-p", str(upload_dir), "--dir-mode", "zip"]
                if public:
                    cmd.append("-u")
            proc = subprocess.run(cmd, check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"Kaggle dataset publish failed (exit {proc.returncode}).")
        console.print(f"[bold green]Published Kaggle Dataset:[/bold green] {clean_slug}")
    except Exception as exc:
        _handle_error(exc)


# ---------------------------------------------------------------------------
# Feature Packs & Splits commands
# ---------------------------------------------------------------------------
@pack_app.command("list")
def pack_list(kind: str | None = typer.Option(None, "--kind", help="feature_pack | split | dataset")) -> None:
    """List registered Feature Packs, splits, and datasets."""
    try:
        packs = _client().request("GET", "/api/packs", params={"kind": kind})
        table = Table(title="Packs & Splits")
        table.add_column("Kind")
        table.add_column("Name@Version", style="cyan")
        table.add_column("Size (MB)", justify="right")
        table.add_column("Split Hash")
        table.add_column("Public URL / Key")
        for p in packs:
            mb = round(float(p.get("size_bytes", 0)) / (1024 * 1024), 2)
            table.add_row(
                p["kind"],
                f"{p['name']}@{p['version']}",
                f"{mb:.2f}",
                (p.get("split_hash") or "-")[:12],
                p.get("public_url") or p["remote_key"],
            )
        console.print(table)
    except Exception as exc:
        _handle_error(exc)


@pack_app.command("publish")
def pack_publish(
    name: str = typer.Argument(...),
    version: str = typer.Option(..., "--version", "-v"),
    local_path: Path = typer.Argument(...),
    kind: str = typer.Option("feature_pack", "--kind", help="feature_pack | split | dataset"),
    split_hash: str = typer.Option("", "--split-hash"),
    note: str = typer.Option("", "--note"),
) -> None:
    """Pack, hash, upload through Hub, and register a versioned Pack or split."""
    try:
        hub_url, token = load_cli_config()
        if not local_path.exists():
            raise FileNotFoundError(f"Path not found: {local_path}")
        storage = HubHTTPSBackend(hub_url=hub_url, api_token=token)
        prefix = {"feature_pack": "feature-packs", "split": "splits", "dataset": "datasets"}.get(kind, "feature-packs")

        with tempfile.TemporaryDirectory(prefix="modelshub_pack_") as tmp_dir:
            if local_path.is_dir():
                upload_file = Path(tmp_dir) / f"{name}_{version}.tar.gz"
                with tarfile.open(upload_file, "w:gz") as tar:
                    for item in sorted(local_path.rglob("*")):
                        tar.add(item, arcname=str(item.relative_to(local_path)))
            else:
                upload_file = local_path

            digest = sha256_file(upload_file)
            size_bytes = upload_file.stat().st_size
            remote_key = f"{prefix}/{name}/{version}/{upload_file.name}"
            storage.upload_file(upload_file, remote_key)

        effective_split_hash = split_hash or (digest[:16] if kind == "split" else "")
        res = _client().request(
            "POST",
            "/api/packs",
            json_body={
                "name": name,
                "version": version,
                "kind": kind,
                "sha256": digest,
                "split_hash": effective_split_hash,
                "size_bytes": size_bytes,
                "remote_key": remote_key,
                "metadata": {"note": note},
            },
        )
        console.print(f"[bold green]Published {res['name']}@{res['version']}[/bold green] (sha256={digest[:16]})")
    except Exception as exc:
        _handle_error(exc)


@pack_app.command("pull")
def pack_pull(
    spec: str = typer.Argument(..., help="Pack spec '<name>@<version|latest>'"),
    output_dir: Path = typer.Option(Path("./pulled_pack"), "--output-dir", "-o"),
    kind: str = typer.Option("feature_pack", "--kind"),
) -> None:
    """Download a Pack or split via Public HTTPS (SHA-256 verified) with Hub fallback."""
    try:
        hub_url, token = load_cli_config()
        name, version = spec.split("@", 1) if "@" in spec else (spec, "latest")
        meta = _client().request("GET", f"/api/packs/{name}/{version}", params={"kind": kind})
        public_base = ""
        if meta.get("public_url") and meta["remote_key"] in meta["public_url"]:
            public_base = meta["public_url"].split(meta["remote_key"], 1)[0].rstrip("/")
        storage = HubHTTPSBackend(hub_url=hub_url, api_token=token, public_base_url=public_base)
        dest = output_dir / Path(meta["remote_key"]).name
        storage.download_file(meta["remote_key"], dest, expected_sha256=meta.get("sha256") or None)
        console.print(f"[bold green]Downloaded to[/bold green] {dest}")
    except Exception as exc:
        _handle_error(exc)


# ---------------------------------------------------------------------------
# Model retrieval commands
# ---------------------------------------------------------------------------
@model_app.command("list")
def model_list(
    experiment: str | None = typer.Option(None, "--experiment", "-e"),
    runs: bool = typer.Option(False, "--runs", "-r"),
    limit: int = typer.Option(15, "--limit", "-n"),
) -> None:
    """List registered MLflow models (and optionally recent runs)."""
    try:
        load_dotenv_file()
        data = list_remote_models(experiment_name=experiment, include_runs=runs, limit=limit)
        table = Table(title="MLflow Registered Models")
        table.add_column("Model Name", style="cyan")
        table.add_column("Latest Version", style="bold")
        table.add_column("Key Metric", style="green")
        table.add_column("Source Run ID")
        for m in data.get("registered_models", []):
            table.add_row(str(m["name"]), str(m["latest_version"]), str(m.get("key_metric") or "-"), str(m.get("run_id") or "-"))
        console.print(table)
        if runs:
            r_table = Table(title="Recent MLflow Runs")
            r_table.add_column("Run ID", style="cyan")
            r_table.add_column("Run Name")
            r_table.add_column("Status")
            r_table.add_column("Key Metric", style="green")
            for r in data.get("runs", []):
                r_table.add_row(str(r["run_id"]), str(r["run_name"]), str(r["status"]), str(r.get("key_metric") or "-"))
            console.print(r_table)
    except Exception as exc:
        _handle_error(exc)


@model_app.command("pull")
def model_pull(
    target: str = typer.Argument(..., help="'<model>@<ver>', 'run:<run_id>', or 'storage:<job_id>'"),
    output_dir: Path | None = typer.Option(None, "--output-dir", "-o"),
    variant: str = typer.Option("auto", "--variant", help="auto | best | best_ema | last | all"),
    include_plots: bool = typer.Option(False, "--include-plots"),
    via_hub: bool = typer.Option(True, "--via-hub/--direct-ftp"),
) -> None:
    """Pull a remotely trained model together with its configs & metadata."""
    try:
        storage = _resolve_storage(via_hub) if target.lower().startswith(("storage:", "aruba:")) else None
        meta = pull_remote_model(
            target,
            output_dir=output_dir,
            variant=variant,
            include_plots=include_plots,
            storage=storage,
        )
        console.print(f"[bold green]Pulled {meta['target']}[/bold green] -> {meta['output_dir']}")
        console.print(f"  Primary weight: {meta['primary_weight']}")
    except Exception as exc:
        _handle_error(exc)


# ---------------------------------------------------------------------------
# Job dispatch, monitoring & diagnostics
# ---------------------------------------------------------------------------
@app.command("submit")
def submit(
    config: str = typer.Option(..., "--config", "-c", help="Repo-relative config YAML path"),
    backend: str = typer.Option("kaggle", "--backend", "-b", help="kaggle | colab"),
    gpu: str | None = typer.Option(None, "--gpu", help="e.g. 2xT4, P100, L4, A100"),
    model_family: str = typer.Option("custom", "--model-family"),
    entrypoint: str | None = typer.Option(None, "--entrypoint"),
    dataset: str | None = typer.Option(None, "--dataset", "-d", help="Layered-batch dataset spec 'name@version'"),
    batches: str | None = typer.Option(None, "--batches", help="Comma-separated explicit batch list"),
    gdrive_cache_dir: str | None = typer.Option(None, "--gdrive-cache-dir"),
    feature_pack: str | None = typer.Option(None, "--feature-pack"),
    split: str | None = typer.Option(None, "--split"),
    branch: str | None = typer.Option(None, "--branch"),
    kaggle_dataset: list[str] | None = typer.Option(None, "--kaggle-dataset"),
    resume_run_id: str | None = typer.Option(None, "--resume-run-id"),
    resume_checkpoint: str | None = typer.Option(None, "--resume-checkpoint"),
    max_runtime_minutes: int = typer.Option(660, "--max-runtime-minutes"),
    override: list[str] | None = typer.Option(None, "--override"),
) -> None:
    """Submit a cloud training job to Kaggle or Google Colab."""
    try:
        payload: dict[str, Any] = {
            "backend": backend.lower(),
            "gpu": gpu,
            "model_family": model_family,
            "runner_mode": "dataset" if dataset else "contract",
            "entrypoint": entrypoint,
            "config_path": normalize_posix_path(config),
            "dataset_spec": dataset,
            "batches": [b.strip() for b in batches.split(",") if b.strip()] if batches else [],
            "gdrive_cache_dir": gdrive_cache_dir,
            "feature_pack_spec": feature_pack,
            "split_spec": split,
            "git_branch": branch or _detect_git_branch(),
            "kaggle_dataset_sources": list(kaggle_dataset or []),
            "resume_run_id": resume_run_id,
            "resume_checkpoint_remote": normalize_posix_path(resume_checkpoint) if resume_checkpoint else None,
            "max_runtime_minutes": max_runtime_minutes,
            "overrides": list(override or []),
        }
        res = _client().request("POST", "/api/jobs/submit", json_body=payload)
        console.print(
            f"[bold green]Submitted job:[/bold green] {res['job_id']} "
            f"(backend={res['backend']}, gpu={res['gpu']}, slot={res.get('kaggle_slot') or '-'})"
        )
    except Exception as exc:
        _handle_error(exc)


@app.command("status")
def status(
    job_id: str | None = typer.Argument(None),
    backend: str | None = typer.Option(None, "--backend", "-b"),
    state: str | None = typer.Option(None, "--status", "-s"),
    limit: int = typer.Option(20, "--limit", "-n"),
) -> None:
    """List jobs or inspect a single job record."""
    try:
        if job_id:
            console.print_json(json.dumps(_client().request("GET", f"/api/jobs/{job_id}")))
            return
        data = _client().request(
            "GET", "/api/jobs", params={"backend": backend, "status": state, "limit": limit}
        )
        table = Table(title=f"ModelsHub Jobs [{len(data.get('jobs', []))}/{data.get('total', 0)}]")
        table.add_column("Job ID", style="cyan")
        table.add_column("Author")
        table.add_column("Model")
        table.add_column("Backend")
        table.add_column("Status", style="bold")
        table.add_column("Updated")
        for j in data.get("jobs", []):
            table.add_row(
                j["job_id"],
                j.get("author_name") or j["created_by"],
                j.get("model_family") or "-",
                j["backend"],
                j["status"],
                j.get("updated_at") or "",
            )
        console.print(table)
    except Exception as exc:
        _handle_error(exc)


@app.command("stop")
def stop_job(job_id: str = typer.Argument(..., help="Job ID to stop/cancel")) -> None:
    """Stop a queued or running job."""
    try:
        res = _client().request("POST", f"/api/jobs/{job_id}/stop")
        console.print(f"[bold yellow]Stopped {job_id}:[/bold yellow] {res.get('detail')}")
    except Exception as exc:
        _handle_error(exc)


@app.command("logs")
def logs(
    job_id: str = typer.Argument(...),
    tail: int = typer.Option(200, "--tail"),
) -> None:
    """Fetch trailing redacted logs for a job."""
    try:
        res = _client().request("GET", f"/api/jobs/{job_id}/logs", params={"tail": tail})
        console.print(res.get("logs", ""))
    except Exception as exc:
        _handle_error(exc)


@app.command("kaggle-logs")
def kaggle_logs(
    slug: str | None = typer.Option(None, "--slug"),
    tail_chars: int = typer.Option(8000, "--tail-chars"),
) -> None:
    """Fetch trailing execution log from your Kaggle kernel."""
    try:
        res = _client().request(
            "GET", "/api/compute/kaggle/logs", params={"slug": slug, "tail_chars": tail_chars}
        )
        console.print(f"[bold cyan]Kaggle Kernel:[/bold cyan] {res.get('slug')} ({res.get('message')})")
        console.print(res.get("logs") or "(no logs yet)")
    except Exception as exc:
        _handle_error(exc)


@app.command("overview")
def overview() -> None:
    """Show Hub health, storage cache, personal credential readiness, and recent jobs."""
    try:
        data = _client().request("GET", "/api/overview")
        console.print(f"[bold cyan]{data.get('project_name', 'ModelsHub')}[/bold cyan] ({data.get('timestamp_utc')})")
        console.print(f"  User   : {data['user']['display_name']} ({data['user']['role']})")
        console.print(f"  MLflow : {data.get('mlflow_uri')}")
        st = data.get("storage", {})
        console.print(f"  Storage: {st.get('base_dir')} | SSD Cache={st.get('ssd_cache_mb')} MB")
        creds = data.get("credentials_summary", {})
        console.print(f"  Creds  : kaggle={creds.get('kaggle')} colab={creds.get('colab')} mlflow={creds.get('mlflow')}")
    except Exception as exc:
        _handle_error(exc)


@app.command("clear")
def clear_jobs(
    status_filter: str | None = typer.Option(None, "--status", "-s"),
    backend: str | None = typer.Option(None, "--backend", "-b"),
    all_jobs: bool = typer.Option(False, "--all"),
    keep_latest: int = typer.Option(0, "--keep-latest"),
) -> None:
    """Prune old/clutter job records and logs (admin only)."""
    try:
        payload: dict[str, Any] = {"all": all_jobs, "keep_latest": max(0, int(keep_latest))}
        if status_filter:
            payload["statuses"] = [s.strip() for s in status_filter.split(",") if s.strip()]
        if backend:
            payload["backend"] = backend
        res = _client().request("POST", "/api/jobs/prune", json_body=payload)
        console.print(f"[bold green]Cleared {res.get('deleted', 0)} job(s)[/bold green] ({res.get('remaining', 0)} remaining)")
    except Exception as exc:
        _handle_error(exc)


@app.command("doctor")
def doctor() -> None:
    """Check Hub connectivity, auth, and storage write/read/delete permissions."""
    try:
        hub_url, _ = load_cli_config()
        health = httpx.get(f"{hub_url}/health", timeout=15.0)
        health.raise_for_status()
        console.print(f"[green]✓ /health:[/green] {health.json()}")
        me = _client().request("GET", "/api/me")
        console.print(f"[green]✓ Auth:[/green] {me['display_name']} ({me['email']}, method={me['auth_method']})")
        probe = _client().request("POST", "/api/storage/test-write")
        if probe.get("ok"):
            console.print(f"[bold green]✓ Storage probe OK[/bold green] ({probe.get('latency_ms')} ms)")
        else:
            raise RuntimeError(f"Storage probe failed: {probe.get('error')}")
    except Exception as exc:
        _handle_error(exc)


@app.command("speedtest")
def speedtest(
    size_mb: int = typer.Option(10, "--size-mb", help="MB for PC <-> Hub test (1-100)"),
    storage_mb: int = typer.Option(5, "--storage-mb", help="MB for Hub <-> Storage test (0 to skip)"),
) -> None:
    """Measure PC <-> Hub and Hub <-> Storage throughput."""
    try:
        hub_url, token = load_cli_config()
        clamped_mb = max(1, min(100, int(size_mb)))
        chunk = b"\x00" * (1024 * 1024)
        headers = {"Authorization": f"Bearer {token}"}

        def _gen():
            for _ in range(clamped_mb):
                yield chunk

        with httpx.Client(timeout=300.0) as client:
            t0 = time.monotonic()
            r_up = client.put(
                f"{hub_url}/api/diag/speedtest/upload",
                content=_gen(),
                headers={**headers, "Content-Length": str(clamped_mb * 1024 * 1024)},
            )
            r_up.raise_for_status()
            up_s = max(1e-6, time.monotonic() - t0)
            console.print(f"[green]✓ PC -> Hub Upload:[/green] {clamped_mb / up_s:.2f} MB/s")

            t1 = time.monotonic()
            dl_bytes = 0
            with client.stream(
                "GET",
                f"{hub_url}/api/diag/speedtest/download",
                params={"size_mb": clamped_mb},
                headers=headers,
            ) as r_dl:
                r_dl.raise_for_status()
                for part in r_dl.iter_bytes(chunk_size=1024 * 1024):
                    dl_bytes += len(part)
            dl_s = max(1e-6, time.monotonic() - t1)
            console.print(f"[green]✓ Hub -> PC Download:[/green] {(dl_bytes / (1024 * 1024)) / dl_s:.2f} MB/s")

        if storage_mb > 0:
            res = _client().request("POST", "/api/diag/speedtest/storage", params={"size_mb": storage_mb})
            if res.get("ok"):
                console.print(
                    f"[green]✓ Hub <-> Storage:[/green] UP {res['upload_mb_per_sec']} MB/s · DOWN {res['download_mb_per_sec']} MB/s"
                )
            else:
                console.print(f"[bold red]✗ Storage speedtest failed:[/bold red] {res.get('error')}")
    except Exception as exc:
        _handle_error(exc)


@app.command("init-storage")
def init_storage() -> None:
    """Create default project folders and upload .htaccess (admin only)."""
    try:
        res = _client().request("POST", "/api/storage/init-storage")
        console.print(f"[bold green]Initialized storage folders:[/bold green] {res.get('folders')}")
    except Exception as exc:
        _handle_error(exc)


@app.command("mlflow-check")
def mlflow_check(
    uri: str | None = typer.Option(None, "--uri"),
    auth_mode: str = typer.Option("auto", "--auth-mode"),
    smoke_test: bool = typer.Option(False, "--smoke-test"),
) -> None:
    """Verify MLflow connectivity, OIDC/Access Key auth, and optional artifact write smoke test."""
    refresher = None
    try:
        resolved_uri, mode, refresher = configure_mlflow_auth(tracking_uri=uri, auth_mode=auth_mode)
        info = verify_mlflow_connection(resolved_uri)
        console.print(f"[green]✓ MLflow preflight OK[/green] ({resolved_uri}, mode={mode}, {info})")
        if smoke_test:
            res = run_mlflow_smoke_test(resolved_uri)
            console.print(f"[bold green]✓ MLflow smoke test OK[/bold green] (run_id={res['run_id']})")
    except Exception as exc:
        _handle_error(exc)
    finally:
        if refresher:
            refresher.stop()


@colab_app.command("usage")
def colab_usage() -> None:
    """Query your remaining Google Colab Compute Units."""
    try:
        res = _client().request("GET", "/api/compute/quota")
        colab = res.get("colab", {})
        console.print(colab.get("stdout") or colab.get("stderr") or colab.get("error") or "(not configured)")
    except Exception as exc:
        _handle_error(exc)


@colab_app.command("stop-all")
def colab_stop_all() -> None:
    """Stop all of your active Google Colab sessions."""
    try:
        res = _client().request("POST", "/api/compute/colab/stop-all")
        console.print(res.get("stdout") or res.get("stderr") or "(done)")
    except Exception as exc:
        _handle_error(exc)


@cache_app.command("status")
def cache_status() -> None:
    """Show Hub SSD cache size and cached archive files."""
    try:
        data = _client().request("GET", "/api/overview", params={"limit": 1})
        st = data.get("storage", {})
        console.print(f"[bold cyan]Hub SSD Cache:[/bold cyan] {st.get('ssd_cache_mb', 0)} MB")
        for item in st.get("cached_files", []):
            console.print(f"  - {item['path']} ({item['size_mb']} MB)")
    except Exception as exc:
        _handle_error(exc)


@cache_app.command("clear")
def cache_clear() -> None:
    """Clear all cached archives from the Hub SSD cache (admin only)."""
    try:
        res = _client().request("DELETE", "/api/cache")
        console.print(
            f"[bold green]Cleared Hub SSD cache:[/bold green] removed {res.get('deleted_files', 0)} file(s), freed {res.get('freed_mb', 0)} MB."
        )
    except Exception as exc:
        _handle_error(exc)


@notify_app.command("set-chat")
def notify_set_chat(chat_id: str = typer.Argument(..., help="Your Telegram chat ID")) -> None:
    """Save your personal Telegram chat ID for job notifications."""
    try:
        _client().request("PATCH", "/api/me/preferences", json_body={"telegram_chat_id": chat_id.strip()})
        console.print(f"[bold green]Saved Telegram chat_id:[/bold green] {chat_id.strip()}")
    except Exception as exc:
        _handle_error(exc)


@notify_app.command("set-discord")
def notify_set_discord(webhook_url: str = typer.Argument(..., help="Your Discord Webhook URL")) -> None:
    """Save your personal Discord Webhook URL for job notifications."""
    try:
        _client().request("PATCH", "/api/me/preferences", json_body={"discord_webhook_url": webhook_url.strip()})
        console.print("[bold green]Saved Discord webhook URL.[/bold green]")
    except Exception as exc:
        _handle_error(exc)


@notify_app.command("set-webhook")
def notify_set_webhook(webhook_url: str = typer.Argument(..., help="Your generic JSON Webhook URL")) -> None:
    """Save your personal generic JSON Webhook URL for job notifications."""
    try:
        _client().request("PATCH", "/api/me/preferences", json_body={"webhook_url": webhook_url.strip()})
        console.print("[bold green]Saved generic webhook URL.[/bold green]")
    except Exception as exc:
        _handle_error(exc)


@notify_app.command("test")
def notify_test(
    channel: str = typer.Option("telegram", "--channel", "-c", help="telegram | discord | webhook"),
    target: str | None = typer.Option(None, "--target", "--chat-id", help="Optional override chat ID or webhook URL"),
) -> None:
    """Send a test notification through Telegram, Discord, or Generic Webhook."""
    try:
        res = _client().request(
            "POST",
            "/api/notifications/test",
            json_body={"channel": channel.lower(), "target": target},
        )
        color = "green" if res.get("ok") else "red"
        console.print(f"[bold {color}]{channel}:[/bold {color}] {res.get('detail')}")
    except Exception as exc:
        _handle_error(exc)


if __name__ == "__main__":
    app()
