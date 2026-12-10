import hashlib
import hmac
import json
import importlib

from fastapi.testclient import TestClient

from app.auth import COOKIE_NAME, create_session_token
from app.config import settings
from app.db import init_db
from app.main import app


def get_authed_client(tmp_path) -> TestClient:
    settings.database_path = str(tmp_path / "test_deployd.db")
    init_db()
    client = TestClient(app)
    token = create_session_token("darkbits018")
    client.cookies.set(COOKIE_NAME, token)
    return client


def test_health():
    client = TestClient(app)
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_projects_and_build_detail(tmp_path):
    client = get_authed_client(tmp_path)
    res = client.get("/api/projects")
    assert res.status_code == 200
    projects = res.json()
    assert len(projects) >= 2

    ov = client.get("/api/projects/billing-app/services/billing-api")
    assert ov.status_code == 200
    assert ov.json()["service"]["runs"][0]["id"] == 1

    bd = client.get("/api/projects/billing-app/services/billing-api/builds/1")
    assert bd.status_code == 200
    assert len(bd.json()["stages"]) == 4


def test_webhook_rejects_bad_signature(tmp_path):
    client = get_authed_client(tmp_path)
    res = client.post("/api/webhooks/github", json={"ref": "refs/heads/main"})
    assert res.status_code == 401


def test_webhook_accepts_valid_signature(tmp_path):
    client = get_authed_client(tmp_path)
    payload = json.dumps(
        {
            "ref": "refs/heads/main",
            "repository": {"full_name": "darkbits018/billing-app"},
            "head_commit": {"message": "test push"},
        }
    ).encode("utf-8")
    sig = "sha256=" + hmac.new(settings.webhook_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()

    res = client.post(
        "/api/webhooks/github",
        content=payload,
        headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"},
    )
    assert res.status_code == 200
    assert "billing-api" in res.json()["triggered"]


def test_delete_project_requires_cleanup_before_removing_records(tmp_path, monkeypatch):
    client = get_authed_client(tmp_path)
    projects_router = importlib.import_module("app.routers.projects")
    cleaned: list[tuple[str, str]] = []

    async def fake_cleanup(project_id: str, deployment_mode: str, root):
        cleaned.append((project_id, deployment_mode))

    monkeypatch.setattr(projects_router, "cleanup_project", fake_cleanup)
    created = client.post(
        "/api/projects",
        json={
            "name": "Delete Me",
            "deployment_mode": "systemd",
            "frontend": {
                "repo": "https://github.com/acme/delete-fe.git",
                "branch": "main",
                "domain": "delete.example.com",
                "port": 8080,
                "build_command": "npm run build",
                "output_dir": "dist",
            },
            "backend": {
                "repo": "https://github.com/acme/delete-be.git",
                "branch": "main",
                "domain": "api.delete.example.com",
                "port": 8000,
                "health_path": "/api/health",
            },
        },
    )
    assert created.status_code == 201

    deleted = client.delete("/api/projects/delete-me")

    assert deleted.status_code == 204
    assert cleaned == [("delete-me", "systemd")]
    assert client.get("/api/projects/delete-me/deployment-status").status_code == 404


def test_delete_project_keeps_records_when_cleanup_fails(tmp_path, monkeypatch):
    client = get_authed_client(tmp_path)
    projects_router = importlib.import_module("app.routers.projects")

    async def failed_cleanup(project_id: str, deployment_mode: str, root):
        raise projects_router.ProjectCleanupError("service stop failed")

    monkeypatch.setattr(projects_router, "cleanup_project", failed_cleanup)
    created = client.post(
        "/api/projects",
        json={
            "name": "Keep Me",
            "deployment_mode": "systemd",
            "frontend": {
                "repo": "https://github.com/acme/keep-fe.git",
                "branch": "main",
                "domain": "keep.example.com",
                "port": 8081,
                "build_command": "npm run build",
                "output_dir": "dist",
            },
            "backend": {
                "repo": "https://github.com/acme/keep-be.git",
                "branch": "main",
                "domain": "api.keep.example.com",
                "port": 8001,
                "health_path": "/api/health",
            },
        },
    )
    assert created.status_code == 201

    deleted = client.delete("/api/projects/keep-me")

    assert deleted.status_code == 502
    assert client.get("/api/projects/keep-me/deployment-status").status_code == 200


def test_logs_by_date(tmp_path):
    client = get_authed_client(tmp_path)
    res = client.get("/api/logs/billing-app/billing-api?date=2026-12-04")
    assert res.status_code == 200
    data = res.json()
    assert data["date"] == "2026-12-04"
    assert len(data["lines"]) >= 1

    bad = client.get("/api/logs/billing-app/billing-api?date=not-a-date")
    assert bad.status_code == 400


def test_create_project_generates_configs(tmp_path):
    client = get_authed_client(tmp_path)
    res = client.post(
        "/api/projects",
        json={
            "name": "Shop API",
            "domain": "shop.yourdomain.com",
            "repo": "darkbits018/shop",
            "db_name": "shop_db",
            "services": [
                {"name": "api", "kind": "FastAPI", "port": 8003, "branch": "main"},
                {"name": "ui", "kind": "React", "port": None, "branch": "main"},
            ],
        },
    )
    assert res.status_code == 201
    data = res.json()
    assert data["project"]["id"] == "shop-api"
    assert len(data["project"]["services"]) == 2
    assert "server_name shop.yourdomain.com;" in data["generated"]["nginx_conf"]
    assert "shop-api-api.service" in data["generated"]["systemd_units"]


def test_create_two_repo_compose_project_returns_deployment_plan(tmp_path):
    client = get_authed_client(tmp_path)
    res = client.post(
        "/api/projects",
        json={
            "name": "Storefront",
            "deployment_mode": "compose",
            "frontend": {
                "repo": "https://github.com/acme/store-fe.git",
                "branch": "main",
                "domain": "shop.example.com",
                "build_command": "npm run build",
                "output_dir": "dist",
            },
            "backend": {
                "repo": "https://github.com/acme/store-be.git",
                "branch": "main",
                "domain": "api.shop.example.com",
                "port": 8010,
                "health_path": "/api/health",
            },
            "environment": {"DATABASE_URL": "postgresql://secret"},
        },
    )
    assert res.status_code == 201
    data = res.json()
    assert data["project"]["deployment_mode"] == "compose"
    assert "postgresql://secret" not in res.text


def test_create_project_rejects_unsafe_repository_and_port(tmp_path):
    client = get_authed_client(tmp_path)
    res = client.post(
        "/api/projects",
        json={
            "name": "Unsafe",
            "deployment_mode": "systemd",
            "frontend": {
                "repo": "https://github.com/acme/unsafe.git",
                "branch": "main",
                "domain": "unsafe.example.com",
                "build_command": "npm run build",
                "output_dir": "dist",
            },
            "backend": {
                "repo": "file:///tmp/unsafe",
                "branch": "main; rm -rf /",
                "domain": "api.unsafe.example.com",
                "port": 1,
                "health_path": "/api/health",
            },
        },
    )
    assert res.status_code == 422


def test_project_deployment_plan_and_queue(tmp_path, monkeypatch):
    client = get_authed_client(tmp_path)
    created = client.post(
        "/api/projects",
        json={
            "name": "Deployable Store",
            "deployment_mode": "systemd",
            "frontend": {
                "repo": "https://github.com/acme/store-fe.git",
                "branch": "main",
                "domain": "store.example.com",
            },
            "backend": {
                "repo": "https://github.com/acme/store-be.git",
                "branch": "main",
                "domain": "api.store.example.com",
                "port": 8011,
            },
            "environment": {"TOKEN": "do-not-return"},
        },
    )
    assert created.status_code == 201

    plan = client.get("/api/projects/deployable-store/deployment-plan")
    assert plan.status_code == 200
    assert plan.json()["project"]["deployment_mode"] == "systemd"
    assert "do-not-return" not in plan.text
    assert "deployable-store-backend.service" in plan.json()["generated"]["systemd_units"]

    projects_router = importlib.import_module("app.routers.projects")
    queued: list[tuple[str, str | None]] = []

    async def fake_deploy(project_id: str, branch: str | None = None):
        queued.append((project_id, branch))

    monkeypatch.setattr(projects_router, "execute_project_deploy", fake_deploy)
    deploy = client.post("/api/projects/deployable-store/deploy", json={"branch": "main"})
    assert deploy.status_code == 202
    assert queued == [("deployable-store", "main")]

    status = client.get("/api/projects/deployable-store/deployment-status")
    assert status.status_code == 200
    assert status.json()["status"] == "deploying"
    assert len(status.json()["services"]) == 2
