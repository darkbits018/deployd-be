import json
import re
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, Field, field_validator, model_validator

from app.auth import get_current_user
from app.config import settings
from app.db import get_conn
from app.deployer import execute_deploy, execute_project_deploy
from app.deployment_models import BackendInput, DeploymentInput, DeploymentMode, FrontendInput, _validate_branch
from app.deployment_planner import build_deployment_plan, render_compose_file, render_proxy_preview, render_systemd_units
from app.systemd_ctl import get_service_metrics, restart_systemd_unit
from app.project_cleanup import ProjectCleanupError, cleanup_project

router = APIRouter(prefix="/api/projects", tags=["projects"], dependencies=[Depends(get_current_user)])


class DeployRequest(BaseModel):
    branch: str = "main"

    _branch = field_validator("branch")(_validate_branch)


class ProjectDeployRequest(BaseModel):
    branch: str | None = None

    @field_validator("branch")
    @classmethod
    def validate_branch(cls, value: str | None) -> str | None:
        return _validate_branch(value) if value is not None else None


class NewServiceInput(BaseModel):
    name: str
    kind: str = "FastAPI"
    port: int | None = 8003
    branch: str = "main"


class CreateProjectRequest(BaseModel):
    name: str
    domain: str = ""
    repo: str = ""
    db_name: str = "None"
    services: list[NewServiceInput] = []
    deployment_mode: DeploymentMode | None = None
    frontend: FrontendInput | None = None
    backend: BackendInput | None = None
    environment: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_deployment_fields(self):
        if self.deployment_mode is not None:
            if not self.frontend or not self.backend:
                raise ValueError("frontend and backend repositories are required")
            for key in self.environment:
                if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", key):
                    raise ValueError("environment variable names must be uppercase identifiers")
        return self


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-") or "app"


def _render_nginx_conf(project_id: str, domain: str, api_port: int | None) -> str:
    api_block = (
        f"    location /api/ {{\n"
        f"        proxy_pass http://127.0.0.1:{api_port};\n"
        f"        proxy_set_header Host $host;\n"
        f"        proxy_set_header X-Real-IP $remote_addr;\n"
        f"        proxy_buffering off;\n"
        f"    }}\n"
        if api_port
        else ""
    )
    return (
        f"server {{\n"
        f"    listen 80;\n"
        f"    server_name {domain};\n\n"
        f"    root /var/www/{project_id};\n"
        f"    index index.html;\n\n"
        f"    location / {{\n"
        f"        try_files $uri $uri/ /index.html;\n"
        f"    }}\n"
        f"{api_block}}}\n"
    )


def _render_systemd_unit(project_id: str, service_id: str, port: int | None) -> str:
    cmd = (
        f"/opt/apps/{service_id}/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port {port}"
        if port
        else f"/opt/apps/{service_id}/.venv/bin/python -m app.worker"
    )


def _deployment_input_from_row(row) -> DeploymentInput:
    if not row["frontend_repo"] or not row["backend_repo"]:
        raise HTTPException(status_code=409, detail="Project has no dual-repository deployment configuration")
    return DeploymentInput(
        deployment_mode=row["deployment_mode"],
        frontend=FrontendInput(
            repo=row["frontend_repo"],
            branch=row["frontend_branch"] or "main",
            domain=row["frontend_domain"],
            port=row["frontend_port"] or 8080,
            build_command=row["frontend_build_command"] or "npm run build",
            output_dir=row["frontend_output_dir"] or "dist",
        ),
        backend=BackendInput(
            repo=row["backend_repo"],
            branch=row["backend_branch"] or "main",
            domain=row["backend_domain"],
            port=row["backend_port"] or 8000,
            health_path=row["backend_health_path"] or "/api/health",
        ),
        environment=json.loads(row["environment_json"] or "{}"),
    )


def _generated_for_row(row) -> dict:
    plan = build_deployment_plan(row["id"], _deployment_input_from_row(row))
    return {
        "nginx_path": None,
        "nginx_conf": None,
        "systemd_units": render_systemd_units(plan) if plan.mode == "systemd" else {},
        "compose_file": render_compose_file(plan) if plan.mode == "compose" else None,
        "proxy_targets": render_proxy_preview(plan)["targets"],
    }
    return (
        f"[Unit]\n"
        f"Description=Deployd service {project_id}/{service_id}\n"
        f"After=network.target postgresql.service\n\n"
        f"[Service]\n"
        f"User=opc\n"
        f"WorkingDirectory=/opt/apps/{service_id}\n"
        f"ExecStart={cmd}\n"
        f"Restart=always\n"
        f"RestartSec=3\n\n"
        f"[Install]\n"
        f"WantedBy=multi-user.target\n"
    )


@router.post("", status_code=201)
def create_project(body: CreateProjectRequest):
    if body.deployment_mode:
        project_id = _slug(body.name)
        with get_conn() as conn:
            exists = conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
            if exists:
                raise HTTPException(status_code=409, detail=f"Project '{project_id}' already exists")
            frontend = body.frontend
            backend = body.backend
            assert frontend and backend
            conn.execute(
                """INSERT INTO projects (
                    id, name, domain, repo, db_name, deployment_mode,
                    frontend_repo, frontend_branch, frontend_domain, frontend_port, frontend_build_command, frontend_output_dir,
                    backend_repo, backend_branch, backend_domain, backend_port, backend_health_path, environment_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    project_id,
                    body.name.strip(),
                    frontend.domain,
                    frontend.repo,
                    body.db_name.strip() or "None",
                    body.deployment_mode,
                    frontend.repo,
                    frontend.branch,
                    frontend.domain,
                    frontend.port,
                    frontend.build_command,
                    frontend.output_dir,
                    backend.repo,
                    backend.branch,
                    backend.domain,
                    backend.port,
                    backend.health_path,
                    json.dumps(body.environment),
                ),
            )
            frontend_unit = (
                f"{project_id}-frontend.service"
                if body.deployment_mode == "systemd"
                else f"compose:{project_id}:frontend"
            )
            backend_unit = (
                f"{project_id}-backend.service"
                if body.deployment_mode == "systemd"
                else f"compose:{project_id}:backend"
            )
            conn.executemany(
                """INSERT INTO services
                    (id, project_id, name, kind, port, unit, app_dir, branch, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        f"{project_id}-frontend",
                        project_id,
                        "frontend",
                        "React",
                        None,
                        frontend_unit,
                        f"/opt/apps/{project_id}/frontend",
                        frontend.branch,
                        "deploying",
                    ),
                    (
                        f"{project_id}-backend",
                        project_id,
                        "backend",
                        "FastAPI",
                        backend.port,
                        backend_unit,
                        f"/opt/apps/{project_id}/backend",
                        backend.branch,
                        "deploying",
                    ),
                ],
            )
        deployment_input = DeploymentInput(
            deployment_mode=body.deployment_mode,
            frontend=frontend,
            backend=backend,
            environment=body.environment,
        )
        plan = build_deployment_plan(project_id, deployment_input)
        generated = {
            "nginx_path": None,
            "nginx_conf": None,
            "systemd_units": render_systemd_units(plan) if body.deployment_mode == "systemd" else {},
            "compose_file": render_compose_file(plan) if body.deployment_mode == "compose" else None,
            "proxy_targets": render_proxy_preview(plan)["targets"],
        }
        return {
            "project": {
                "id": project_id,
                "name": body.name.strip(),
                "domain": frontend.domain,
                "repo": frontend.repo,
                "db": body.db_name.strip() or "None",
                "deployment_mode": body.deployment_mode,
                "frontend": frontend.model_dump(exclude={"repo"}),
                "backend": backend.model_dump(exclude={"repo"}),
                "services": [
                    {
                        "id": f"{project_id}-frontend",
                        "name": "frontend",
                        "kind": "React",
                        "port": None,
                        "unit": frontend_unit,
                        "status": "deploying",
                    },
                    {
                        "id": f"{project_id}-backend",
                        "name": "backend",
                        "kind": "FastAPI",
                        "port": backend.port,
                        "unit": backend_unit,
                        "status": "deploying",
                    },
                ],
            },
            "generated": generated,
        }

    project_id = _slug(body.name)
    if not body.services:
        raise HTTPException(status_code=400, detail="At least one service is required")

    with get_conn() as conn:
        exists = conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail=f"Project '{project_id}' already exists")

        conn.execute(
            "INSERT INTO projects (id, name, domain, repo, db_name) VALUES (?, ?, ?, ?, ?)",
            (project_id, body.name.strip(), body.domain.strip(), body.repo.strip(), body.db_name.strip() or "None"),
        )

        created_services = []
        systemd_units: dict[str, str] = {}
        api_port: int | None = None

        for svc in body.services:
            svc_id = f"{project_id}-{_slug(svc.name)}"
            unit = "nginx.service" if svc.kind.lower() == "react" else f"{svc_id}.service"
            app_dir = f"/var/www/{project_id}" if svc.kind.lower() == "react" else f"/opt/apps/{svc_id}"
            if svc.port and api_port is None:
                api_port = svc.port

            conn.execute(
                "INSERT INTO services (id, project_id, name, kind, port, unit, app_dir, branch, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (svc_id, project_id, svc.name.strip(), svc.kind, svc.port, unit, app_dir, svc.branch, "running"),
            )
            created_services.append(
                {
                    "id": svc_id,
                    "name": svc.name.strip(),
                    "kind": svc.kind,
                    "port": svc.port,
                    "unit": unit,
                    "status": "running",
                }
            )
            if unit != "nginx.service":
                systemd_units[unit] = _render_systemd_unit(project_id, svc_id, svc.port)

    nginx_conf = _render_nginx_conf(project_id, body.domain.strip(), api_port)
    return {
        "project": {
            "id": project_id,
            "name": body.name.strip(),
            "domain": body.domain.strip(),
            "repo": body.repo.strip(),
            "db": body.db_name.strip() or "None",
            "services": created_services,
        },
        "generated": {
            "nginx_path": f"/etc/nginx/conf.d/{project_id}.conf",
            "nginx_conf": nginx_conf,
            "systemd_units": systemd_units,
        },
    }


@router.get("")
def list_projects():
    with get_conn() as conn:
        projects = conn.execute("SELECT * FROM projects").fetchall()
        result = []
        for p in projects:
            svcs = conn.execute("SELECT * FROM services WHERE project_id = ?", (p["id"],)).fetchall()
            result.append(
                {
                    "id": p["id"],
                    "name": p["name"],
                    "domain": p["domain"],
                    "repo": p["repo"],
                    "db": p["db_name"],
                    "deployment_mode": p["deployment_mode"] if p["frontend_repo"] and p["backend_repo"] else None,
                    "services": [
                        {
                            "id": s["id"],
                            "name": s["name"],
                            "kind": s["kind"],
                            "port": s["port"],
                            "unit": s["unit"],
                            "status": get_service_metrics(s["unit"], s["status"])["status"],
                        }
                        for s in svcs
                    ],
                }
            )
        return result


@router.delete("/{project_id}", status_code=204)
async def delete_project(project_id: str):
    with get_conn() as conn:
        project = conn.execute(
            "SELECT id, deployment_mode FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")

    try:
        await cleanup_project(project_id, project["deployment_mode"], Path(settings.deploy_root))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProjectCleanupError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    with get_conn() as conn:
        conn.execute(
            "DELETE FROM build_stages WHERE run_id IN "
            "(SELECT id FROM build_runs WHERE service_id IN "
            "(SELECT id FROM services WHERE project_id = ?))",
            (project_id,),
        )
        conn.execute(
            "DELETE FROM build_runs WHERE service_id IN "
            "(SELECT id FROM services WHERE project_id = ?)",
            (project_id,),
        )
        conn.execute("DELETE FROM services WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    return Response(status_code=204)


@router.get("/{project_id}/deployment-plan")
def get_deployment_plan(project_id: str):
    with get_conn() as conn:
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        generated = _generated_for_row(project)
        return {
            "project": {
                "id": project["id"],
                "name": project["name"],
                "deployment_mode": project["deployment_mode"],
                "frontend_domain": project["frontend_domain"],
                "backend_domain": project["backend_domain"],
            },
            "generated": generated,
        }


@router.post("/{project_id}/deploy", status_code=202)
def trigger_project_deploy(
    project_id: str,
    body: ProjectDeployRequest,
    background_tasks: BackgroundTasks,
):
    with get_conn() as conn:
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        _deployment_input_from_row(project)
    background_tasks.add_task(execute_project_deploy, project_id, body.branch)
    return {"queued": True, "project_id": project_id, "deployment_mode": project["deployment_mode"]}


@router.get("/{project_id}/deployment-status")
def get_deployment_status(project_id: str):
    with get_conn() as conn:
        project = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        services = conn.execute(
            "SELECT id, name, status FROM services WHERE project_id = ? ORDER BY id",
            (project_id,),
        ).fetchall()
        status = "passed" if services and all(s["status"] == "running" for s in services) else "deploying"
        if any(s["status"] == "failed" for s in services):
            status = "failed"
        return {
            "project_id": project_id,
            "status": status,
            "services": [dict(service) for service in services],
        }


@router.get("/{project_id}/services/{service_id}")
def get_service_overview(project_id: str, service_id: str):
    with get_conn() as conn:
        proj = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        svc = conn.execute(
            "SELECT * FROM services WHERE id = ? AND project_id = ?",
            (service_id, project_id),
        ).fetchone()
        if not proj or not svc:
            raise HTTPException(status_code=404, detail="Service not found")

        runs = conn.execute(
            "SELECT * FROM build_runs WHERE service_id = ? ORDER BY id DESC LIMIT 20",
            (service_id,),
        ).fetchall()

        metrics = get_service_metrics(svc["unit"], svc["status"])
        passed = sum(1 for r in runs if r["status"] == "passed")
        success_rate = f"{round((passed / len(runs)) * 100)}%" if runs else "100%"

        return {
            "project": dict(proj),
            "service": {
                **dict(svc),
                **metrics,
                "successRate": success_rate,
                "runs": [
                    {
                        "id": r["id"],
                        "status": r["status"],
                        "branch": r["branch"],
                        "msg": r["commit_msg"],
                        "dur": r["duration"],
                        "ago": r["created_at"],
                    }
                    for r in runs
                ],
            },
        }


@router.get("/{project_id}/services/{service_id}/builds/{run_id}")
def get_build_detail(project_id: str, service_id: str, run_id: int):
    with get_conn() as conn:
        run = conn.execute(
            "SELECT * FROM build_runs WHERE id = ? AND service_id = ?",
            (run_id, service_id),
        ).fetchone()
        if not run:
            raise HTTPException(status_code=404, detail="Build not found")

        stages = conn.execute(
            "SELECT * FROM build_stages WHERE run_id = ? ORDER BY position ASC",
            (run_id,),
        ).fetchall()

        return {
            "id": run["id"],
            "status": run["status"],
            "branch": run["branch"],
            "msg": run["commit_msg"],
            "dur": run["duration"],
            "ago": run["created_at"],
            "stages": [
                {
                    "name": st["name"],
                    "status": st["status"],
                    "dur": st["duration"],
                    "logs": json.loads(st["logs_json"]),
                }
                for st in stages
            ],
        }


@router.post("/{project_id}/services/{service_id}/restart")
def restart_service(project_id: str, service_id: str):
    with get_conn() as conn:
        svc = conn.execute(
            "SELECT * FROM services WHERE id = ? AND project_id = ?",
            (service_id, project_id),
        ).fetchone()
        if not svc:
            raise HTTPException(status_code=404, detail="Service not found")

        ok, msg = restart_systemd_unit(svc["unit"])
        conn.execute(
            "UPDATE services SET status = ? WHERE id = ?",
            ("running" if ok else "failed", service_id),
        )
        return {"ok": ok, "message": msg}


@router.post("/{project_id}/services/{service_id}/deploy")
async def trigger_deploy(
    project_id: str,
    service_id: str,
    body: DeployRequest,
    background_tasks: BackgroundTasks,
):
    with get_conn() as conn:
        svc = conn.execute(
            "SELECT * FROM services WHERE id = ? AND project_id = ?",
            (service_id, project_id),
        ).fetchone()
        if not svc:
            raise HTTPException(status_code=404, detail="Service not found")

    background_tasks.add_task(execute_deploy, service_id, body.branch, f"manual deploy ({body.branch})")
    return {"queued": True, "service_id": service_id, "branch": body.branch}
