from dataclasses import dataclass

from app.deployment_models import BackendInput, DeploymentInput, FrontendInput
from app.config import settings


@dataclass(frozen=True)
class DeploymentPlan:
    project_id: str
    mode: str
    frontend: FrontendInput
    backend: BackendInput
    environment: dict[str, str]
    environment_keys: tuple[str, ...]


def build_deployment_plan(project_id: str, deployment: DeploymentInput) -> DeploymentPlan:
    assert deployment.frontend and deployment.backend
    return DeploymentPlan(
        project_id=project_id,
        mode=deployment.deployment_mode,
        frontend=deployment.frontend,
        backend=deployment.backend,
        environment=dict(deployment.environment),
        environment_keys=tuple(sorted(deployment.environment)),
    )


def render_compose_file(plan: DeploymentPlan) -> str:
    if plan.mode != "compose":
        raise ValueError("Compose output requires a compose deployment plan")
    network_name = f"deployd_{plan.project_id}"
    return f"""services:
  frontend:
    build:
      context: ./frontend
    restart: unless-stopped
    env_file:
      - .env
    expose:
      - \"80\"
    ports:
      - \"127.0.0.1:{plan.frontend.port}:80\"
    networks:
      - project
      - {settings.compose_proxy_network}

  backend:
    build:
      context: ./backend
    restart: unless-stopped
    env_file:
      - .env
    expose:
      - \"{plan.backend.port}\"
    ports:
      - \"127.0.0.1:{plan.backend.port}:{plan.backend.port}\"
    networks:
      - project
      - {settings.compose_proxy_network}
    healthcheck:
      test: [\"CMD-SHELL\", \"curl -fsS http://localhost:{plan.backend.port}{plan.backend.health_path} || exit 1\"]
      interval: 30s
      timeout: 5s
      retries: 3

networks:
  project:
    name: {network_name}
  {settings.compose_proxy_network}:
    external: true
"""


def render_systemd_units(plan: DeploymentPlan) -> dict[str, str]:
    if plan.mode != "systemd":
        raise ValueError("systemd output requires a systemd deployment plan")
    backend_unit = f"""[Unit]
Description=Deployd backend {plan.project_id}
After=network.target

[Service]
User=opc
WorkingDirectory=/opt/apps/{plan.project_id}/backend
EnvironmentFile=-/opt/apps/{plan.project_id}/.env
ExecStart=/opt/apps/{plan.project_id}/backend/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port {plan.backend.port}
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""
    frontend_unit = f"""[Unit]
Description=Deployd frontend {plan.project_id}
After=network.target

[Service]
User=opc
WorkingDirectory=/opt/apps/{plan.project_id}/frontend/{plan.frontend.output_dir}
ExecStart=/usr/bin/python3 -m http.server {plan.frontend.port} --bind 127.0.0.1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""
    return {
        f"{plan.project_id}-backend.service": backend_unit,
        f"{plan.project_id}-frontend.service": frontend_unit,
    }


def render_proxy_preview(plan: DeploymentPlan) -> dict[str, object]:
    if plan.mode == "compose":
        targets = [
            {"domain": plan.frontend.domain, "target": "frontend:80"},
            {"domain": plan.backend.domain, "target": f"backend:{plan.backend.port}"},
        ]
    else:
        targets = [
            {"domain": plan.frontend.domain, "target": f"127.0.0.1:{plan.frontend.port}"},
            {"domain": plan.backend.domain, "target": f"127.0.0.1:{plan.backend.port}"},
        ]
    return {"mode": "preview", "network": settings.compose_proxy_network, "targets": targets}
