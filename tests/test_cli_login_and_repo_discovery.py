"""Tests for Hub Browser Handoff CLI login, OIDC Device Flow error handling, and GitHub repo discovery."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from modelshub.server.app import create_app
from modelshub.server.auth.oidc import AuthentikOIDCClient
from modelshub.server.config import HubSettings


def test_cli_browser_handoff_login_flow(tmp_path: Path) -> None:
    """Verify /api/auth/cli/start -> /auth/cli -> /auth/cli/approve -> /api/auth/cli/poll mints a working PAT."""
    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "storage"),
        hub_allow_dev_auth=True,
        hub_public_url="https://hub.example.com",
    )
    app = create_app(settings=settings)
    client = TestClient(app)

    start = client.post(
        "/api/auth/cli/start",
        json={"token_name": "my-laptop", "client_host": "dev-pc"},
    )
    assert start.status_code == 200
    data = start.json()
    assert data["verification_uri"].startswith("https://hub.example.com/auth/cli?code=")
    assert data["user_code"]

    # Still pending before user approves
    poll1 = client.post(
        "/api/auth/cli/poll",
        json={"request_id": data["request_id"], "poll_secret": data["poll_secret"]},
    )
    assert poll1.status_code == 200
    assert poll1.json()["status"] == "pending"

    # Wrong poll secret is rejected
    bad_poll = client.post(
        "/api/auth/cli/poll",
        json={"request_id": data["request_id"], "poll_secret": "wrong-secret-value"},
    )
    assert bad_poll.status_code == 403

    # User opens confirmation page in browser (dev-auth active)
    page = client.get(f"/auth/cli?code={data['user_code']}")
    assert page.status_code == 200
    assert data["user_code"] in page.text
    csrf_match = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert csrf_match is not None

    # User clicks Approve CLI Login
    approved_page = client.post(
        "/auth/cli/approve",
        data={"request_id": data["request_id"], "csrf_token": csrf_match.group(1)},
    )
    assert approved_page.status_code == 200
    assert "CLI Authorized" in approved_page.text

    # CLI polls and receives one-time PAT
    poll2 = client.post(
        "/api/auth/cli/poll",
        json={"request_id": data["request_id"], "poll_secret": data["poll_secret"]},
    )
    assert poll2.status_code == 200
    body = poll2.json()
    assert body["status"] == "approved"
    assert body["token"].startswith("mhub_pat_")

    # Second poll fails (one-time consumption)
    poll3 = client.post(
        "/api/auth/cli/poll",
        json={"request_id": data["request_id"], "poll_secret": data["poll_secret"]},
    )
    assert poll3.json()["status"] == "error"

    # Minted PAT authenticates /api/me
    me = client.get("/api/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200
    assert me.json()["auth_method"] == "pat"


def test_device_flow_network_error_returns_502_not_500(tmp_path: Path) -> None:
    """Verify transient Authentik HTTP errors return structured 502 instead of unhandled 500."""

    class FailingOIDC(AuthentikOIDCClient):
        def start_device_flow(self) -> dict[str, Any]:
            raise RuntimeError("OIDC device_authorization request failed: timeout")

        def poll_device_flow(self, device_code: str) -> tuple[str, dict[str, Any]]:
            raise RuntimeError("OIDC device token poll request failed: timeout")

    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "storage"),
        hub_allow_dev_auth=True,
    )
    app = create_app(
        settings=settings,
        oidc_client=FailingOIDC("https://auth.example.com/o/app", "cid", "csec"),
    )
    client = TestClient(app)

    r_start = client.post("/api/auth/device/start")
    assert r_start.status_code == 502
    assert "timeout" in r_start.json()["detail"]

    r_poll = client.post("/api/auth/device/poll", json={"device_code": "dev-1234"})
    assert r_poll.status_code == 502
    assert "timeout" in r_poll.json()["detail"]


def test_github_repo_discovery_branches_configs_and_preview(tmp_path: Path) -> None:
    """Verify /api/repo/branches, /api/repo/configs, and /api/repo/config-preview with mock GitHub API."""
    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        url = str(request.url)
        if url.endswith("/branches?per_page=100"):
            return httpx.Response(200, json=[{"name": "main"}, {"name": "new_hub"}, {"name": "dev"}])
        if "/git/trees/new_hub?recursive=1" in url:
            return httpx.Response(
                200,
                json={
                    "tree": [
                        {"path": ".github/workflows/ci.yml", "type": "blob"},
                        {"path": "docker/docker-compose.yml", "type": "blob"},
                        {"path": "detection/configs/rf_detr_seg.yaml", "type": "blob"},
                        {"path": "detection/configs/yolo26x.yaml", "type": "blob"},
                        {"path": "README.md", "type": "blob"},
                    ]
                },
            )
        if "/contents/detection/configs/yolo26x.yaml?ref=new_hub" in url:
            return httpx.Response(
                200,
                text="model: yolo26x.pt\nepochs: 100\nbatch_size: 16\nimgsz: 1024\n",
            )
        return httpx.Response(404, json={"message": "Not Found"})

    settings = HubSettings(
        hub_data_dir=tmp_path / "data",
        hub_local_storage_dir=str(tmp_path / "storage"),
        hub_allow_dev_auth=True,
        repo_url="https://github.com/WindsOf/WOModels.git",
        default_branch="new_hub",
        github_token="ghp_testtoken",
    )
    app = create_app(settings=settings)
    app.state.github_http_transport = httpx.MockTransport(_handler)
    client = TestClient(app)

    r_br = client.get("/api/repo/branches")
    assert r_br.status_code == 200
    assert r_br.json()["branches"][0] == "new_hub"
    assert set(r_br.json()["branches"]) == {"new_hub", "main", "dev"}

    # Second call hits 60s cache (no extra GitHub HTTP call)
    before = len(calls)
    assert client.get("/api/repo/branches").status_code == 200
    assert len(calls) == before

    r_cfg = client.get("/api/repo/configs?branch=new_hub")
    assert r_cfg.status_code == 200
    cfgs = r_cfg.json()["configs"]
    paths = [c["path"] for c in cfgs]
    assert paths == ["detection/configs/rf_detr_seg.yaml", "detection/configs/yolo26x.yaml"]
    assert cfgs[0]["model_family"] == "rf-detr"
    assert cfgs[1]["model_family"] == "yolo"

    r_prev = client.get("/api/repo/config-preview?branch=new_hub&path=detection/configs/yolo26x.yaml")
    assert r_prev.status_code == 200
    summary = r_prev.json()["summary"]
    assert summary["model"] == "yolo26x.pt"
    assert summary["epochs"] == 100
    assert summary["batch_size"] == 16
    assert summary["imgsz"] == 1024

    # Path traversal blocked
    r_bad = client.get("/api/repo/config-preview?branch=new_hub&path=../secret.yaml")
    assert r_bad.status_code == 400
