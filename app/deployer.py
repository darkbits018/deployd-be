import asyncio
import json
import time

import httpx

from app.db import get_conn
from app.deployment_executor import DeploymentStage, execute_compose_deploy, execute_systemd_deploy
from app.deployment_models import BackendInput, DeploymentInput, FrontendInput, _validate_branch
from app.deployment_planner import build_deployment_plan
from app.systemd_ctl import is_systemd_available, restart_systemd_unit


async def _run_shell(cmd: list[str], cwd: str) -> tuple[bool, list[str]]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    lines = out.decode("utf-8", errors="replace").splitlines() or ["(no output)"]
    return proc.returncode == 0, lines


async def execute_deploy(service_id: str, branch: str, commit_msg: str = "manual deploy") -> int:
    with get_conn() as conn:
        svc = conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
        if not svc:
            raise ValueError(f"Service {service_id} not found")

        cur = conn.execute(
            "INSERT INTO build_runs (service_id, status, branch, commit_msg, duration, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (service_id, "deploying", branch, commit_msg, "...", "just now"),
        )
        run_id = int(cur.lastrowid)
        conn.execute("UPDATE services SET status = 'deploying' WHERE id = ?", (service_id,))

    started = time.monotonic()
    stage_defs = ["Pull Code", "Install Deps", "Restart Service", "Health Check"]
    final_status = "passed"

    for idx, stage_name in enumerate(stage_defs):
        t0 = time.monotonic()
        ok = True
        logs: list[str] = []

        if not is_systemd_available():
            await asyncio.sleep(0.3)
            logs = [f"[dev] {stage_name} on {service_id} ({branch}) -> ok"]
        elif stage_name == "Pull Code":
            ok, logs = await _run_shell(["git", "pull", "origin", branch], svc["app_dir"])
        elif stage_name == "Install Deps":
            if svc["kind"] == "FastAPI":
                ok, logs = await _run_shell(
                    [f"{svc['app_dir']}/.venv/bin/pip", "install", "-r", "requirements.txt"],
                    svc["app_dir"],
                )
            else:
                logs = ["Static/non-Python service — skipped"]
        elif stage_name == "Restart Service":
            ok, msg = restart_systemd_unit(svc["unit"])
            logs = [msg]
        elif stage_name == "Health Check":
            if svc["port"]:
                try:
                    async with httpx.AsyncClient(timeout=5) as client:
                        res = await client.get(f"http://127.0.0.1:{svc['port']}/api/health")
                        ok = res.status_code < 500
                        logs = [f"GET http://127.0.0.1:{svc['port']}/api/health -> {res.status_code}"]
                except Exception as exc:
                    ok = False
                    logs = [f"Health check failed: {exc}"]
            else:
                logs = ["No HTTP port configured — skipped"]

        dur = f"{max(1, int(time.monotonic() - t0))}s"
        stage_status = "passed" if ok else "failed"

        with get_conn() as conn:
            conn.execute(
                "INSERT INTO build_stages (run_id, position, name, status, duration, logs_json) VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, idx, stage_name, stage_status, dur, json.dumps(logs)),
            )

        if not ok:
            final_status = "failed"
            break

    total_dur = f"{max(1, int(time.monotonic() - started))}s"
    svc_status = "running" if final_status == "passed" else "failed"

    with get_conn() as conn:
        conn.execute(
            "UPDATE build_runs SET status = ?, duration = ? WHERE id = ?",
            (final_status, total_dur, run_id),
        )
        conn.execute("UPDATE services SET status = ? WHERE id = ?", (svc_status, service_id))

    return run_id


def _project_plan(row, branch: str | None = None):
    if not row["frontend_repo"] or not row["backend_repo"]:
        raise ValueError(f"Project {row['id']} has no dual-repository deployment configuration")
    plan = build_deployment_plan(
        row["id"],
        DeploymentInput(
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
        ),
    )
    if branch is not None:
        branch = _validate_branch(branch)
        plan = plan.__class__(
            project_id=plan.project_id,
            mode=plan.mode,
            frontend=plan.frontend.model_copy(update={"branch": branch}),
            backend=plan.backend.model_copy(update={"branch": branch}),
            environment=plan.environment,
            environment_keys=plan.environment_keys,
        )
    return plan


def _redact(lines: list[str], secrets: dict[str, str]) -> list[str]:
    result = lines
    for secret in secrets.values():
        if secret:
            result = [line.replace(secret, "[REDACTED]") for line in result]
    return result


def _deployment_run_branch(plan, branch: str | None) -> str:
    return branch or plan.backend.branch


async def execute_project_deploy(project_id: str, branch: str | None = None) -> None:
    with get_conn() as conn:
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not project:
            raise ValueError(f"Project {project_id} not found")
        plan = _project_plan(project, branch)
        services = conn.execute(
            "SELECT id FROM services WHERE project_id = ? ORDER BY id",
            (project_id,),
        ).fetchall()
        service_ids = [row["id"] for row in services]
        conn.execute("UPDATE services SET status = 'deploying' WHERE project_id = ?", (project_id,))
        run_ids: dict[str, int] = {}
        for service_id in service_ids:
            cur = conn.execute(
                """INSERT INTO build_runs
                    (service_id, status, branch, commit_msg, duration, created_at)
                    VALUES (?, 'deploying', ?, 'project deployment', '...', 'just now')""",
                (service_id, _deployment_run_branch(plan, branch)),
            )
            run_ids[service_id] = int(cur.lastrowid)

    try:
        if plan.mode == "compose":
            stages = await execute_compose_deploy(plan)
        else:
            stages = await execute_systemd_deploy(plan)
    except Exception as exc:
        stages = [DeploymentStage("Deployment", "failed", [f"Deployment failed: {exc}"])]

    secrets = plan.environment
    final_status = "passed" if stages and all(stage.status == "passed" for stage in stages) else "failed"
    with get_conn() as conn:
        for service_id, run_id in run_ids.items():
            for position, stage in enumerate(stages):
                conn.execute(
                    """INSERT INTO build_stages
                        (run_id, position, name, status, duration, logs_json)
                        VALUES (?, ?, ?, ?, ?, ?)""",
                    (run_id, position, stage.name, stage.status, "...", json.dumps(_redact(stage.logs, secrets))),
                )
            conn.execute(
                "UPDATE build_runs SET status = ?, duration = ? WHERE id = ?",
                (final_status, f"{max(1, len(stages))} stages", run_id),
            )
        conn.execute(
            "UPDATE services SET status = ? WHERE project_id = ?",
            ("running" if final_status == "passed" else "failed", project_id),
        )
